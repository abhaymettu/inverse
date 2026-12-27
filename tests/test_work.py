"""Account for every application call, including fresh verification."""

import itertools
import json
import sqlite3
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from random import Random
from types import SimpleNamespace
from unittest.mock import patch

import inverse
from inverse._selection import select
from inverse._store import Prefixes
from inverse._work import Work


class Gate:
    """Fast and slow routes to the same state. A hidden pass changes the quote."""

    def __init__(self, db):
        self.calls = Counter()
        self.prices = []
        self.adjustment = 0
        db.executescript("""
            CREATE TABLE desk(n INTEGER PRIMARY KEY, pass INTEGER);
            INSERT INTO desk VALUES(0,0);
            CREATE TABLE fare(n INTEGER, op TEXT, dst INTEGER, price INTEGER, PRIMARY KEY(n,op));
            INSERT INTO fare VALUES
                (0,'direct',2,8),(0,'pass',1,1),(0,'refuse',9,1),
                (1,'connect',2,0),(1,'direct',3,8),(2,'finish',3,1),(2,'other',4,4);
        """)

    def actions(self, db):
        self.calls["actions"] += 1
        return [{"op": r[0]} for r in db.execute("SELECT op FROM desk JOIN fare USING(n)")]

    def action_cost(self, db, a):
        self.calls["action_cost"] += 1
        n, fee = db.execute(
            "SELECT n, price - pass*5*(op='direct') FROM desk JOIN fare USING(n) WHERE op=:op",
            a,
        ).fetchone()
        self.prices.append((n, a["op"], fee))
        return fee + (self.adjustment if a["op"] == "finish" else 0)

    def apply(self, db, a):
        self.calls["apply"] += 1
        db.execute(
            "UPDATE desk SET n=(SELECT dst FROM fare WHERE n=desk.n AND op=:op), pass=:op='pass'",
            a,
        )
        if a["op"] == "refuse":
            raise inverse.Rejected("partly written")

    def observe(self, db):
        self.calls["observe"] += 1
        n = db.execute("SELECT n FROM desk").fetchone()[0]
        return {"approved": n >= 3, "lane": max(0, n - 2)}


RATES = {"observe": 2, "actions": 3, "action_cost": 19, "apply": 7}
REQUEST = {
    "target": {"approved": True},
    "minimize": {},
    "action_costs": "app",
    "distinct_by": ["lane"],
}


class WorkTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.app = Gate(self.db)

    def preview(self, **kwargs):
        self.app.calls.clear()
        self.app.prices.clear()
        before = self.db.serialize()
        req = REQUEST | {"work_costs": RATES} | kwargs
        out = inverse.preview(self.db, self.app, **req)
        stats = out["stats"]
        rates = out["bounds"]["work_costs"]
        bill = sum(rates[k] * v for k, v in self.app.calls.items())
        self.assertEqual(stats["work"], bill)
        self.assertEqual(stats["work"], stats["search_work"] + stats["replay_work"])
        self.assertLessEqual(bill, req.get("max_work", bill))
        self.assertEqual(self.app.calls["observe"], stats["output_reads"])
        self.assertEqual(self.app.calls["actions"], stats["action_lists"])
        self.assertEqual(self.app.calls["action_cost"], stats.get("action_cost_calls", 0))
        self.assertEqual(self.app.calls["apply"], stats["action_executions"])
        step = sum(rates.values()) - (0 if req["action_costs"] == "app" else rates["action_cost"])
        replay = sum(rates["observe"] + len(p["actions"]) * step for p in out["plans"])
        self.assertEqual(replay, stats["replay_work"])
        self.assertEqual(before, self.db.serialize())
        self.assertFalse(self.db.in_transaction)
        return out

    def test_reuse_only_identical_states_and_freshly_replay_every_choice(self):
        out = self.preview(strategy="breadth")
        self.assertTrue(out["exhaustive"])
        self.assertEqual([p["cost"] for p in out["plans"]], [2, 5])
        self.assertIn((0, "direct", 8), self.app.prices)
        self.assertIn((1, "direct", 3), self.app.prices)
        # Each outgoing fee at state 2 is looked up once in search, even
        # though both routes are expanded. Both are independently rechecked.
        self.assertEqual(self.app.prices.count((2, "finish", 1)), 2)
        self.assertEqual(self.app.prices.count((2, "other", 4)), 2)
        self.assertEqual(out["stats"]["quote_cache_hits"], 2)
        self.assertEqual(out["stats"]["prefix_executions"], 0)
        self.assertGreater(out["stats"]["prefix_cache_hits"], 0)
        self.assertEqual(out["stats"]["rejected"], 1)
        self.app.adjustment = 1
        before = self.db.serialize()
        with self.assertRaises(inverse.StalePlan):
            inverse.apply(self.db, self.app, out["plans"][0])
        self.assertEqual(before, self.db.serialize())
        self.assertEqual(inverse.apply(self.db, self.app, out["plans"][1])["cost"], 5)

    def test_exact_boundary_for_first_fresh_replay_even_before_expanding(self):
        self.db.execute("UPDATE fare SET dst=3 WHERE n=0 AND op='direct'")
        self.db.commit()
        for rules in ("app", None, [{"match": {}, "cost": 6}]):
            step = sum(RATES.values()) - (0 if rules == "app" else RATES["action_cost"])
            exact = 2 * (RATES["observe"] + step)
            miss = self.preview(action_costs=rules, max_work=exact - 1)
            self.assertEqual((miss["status"], miss["stop"]), ("unknown", "work"))
            hit = self.preview(action_costs=rules, max_work=exact)
            self.assertEqual((hit["status"], hit["stop"]), ("found", "work"))
            self.assertEqual(hit["stats"]["work"], exact)
            self.assertEqual(hit["stats"]["replay_work"], exact // 2)
            self.assertEqual(hit["stats"]["action_lists"], 2)
            self.assertEqual(hit["plans"][0]["actions"], [{"op": "direct"}])
            self.assertFalse(hit["exhaustive"])

    def test_advance_quotes_are_charged_even_when_not_executed(self):
        self.db.execute("UPDATE fare SET dst=3 WHERE n=0 AND op='direct'")
        self.db.commit()
        cap = 2 * (RATES["observe"] + sum(RATES.values())) + RATES["action_cost"]
        out = self.preview(max_steps=1, max_observations=4, max_work=cap)
        self.assertEqual(out["stats"]["advance_quotes"], 1)
        self.assertEqual(out["stats"]["work"], cap)
        self.assertEqual(out["stats"]["action_executions"], 2)
        self.assertEqual(out["stats"]["action_cost_calls"], 3)
        self.assertEqual(out["plans"][0]["cost"], 8)
        self.assertEqual(out["stop"], "work")

    def test_unaffordable_next_quote_leaves_time_to_use_paid_one(self):
        self.db.executescript("""
            UPDATE fare SET dst=3 WHERE n=0 AND op='direct';
            UPDATE fare SET dst=4 WHERE n=0 AND op='pass';
        """)
        # Enough to test the first advance quote but not buy a second.
        out = self.preview(max_steps=1, limit=1, max_observations=5, max_work=94)
        self.assertEqual(out["stats"]["advance_quotes"], 1)
        self.assertEqual(out["stats"]["work"], 94)
        self.assertEqual(out["plans"][0]["cost"], 1)
        self.assertEqual(self.app.prices, [(0, "direct", 8), (0, "pass", 1), (0, "pass", 1)])
        self.assertEqual(out["stop"], "work")

    def test_advance_limit_trades_lookups_for_exploration(self):
        self.db.executescript("""
            UPDATE fare SET dst=3 WHERE n=0 AND op='direct';
            UPDATE fare SET dst=4, price=4 WHERE n=0 AND op='pass';
            UPDATE fare SET op='third', dst=5 WHERE n=0 AND op='refuse';
        """)
        # One spare read after the first success. Advance pricing can find
        # the cheapest edge, but two lookups might consume the work for it.
        args = {"max_steps": 1, "limit": 1, "max_observations": 5}
        for ahead, checks, best in [(0, 0, 4), (1, 1, 4), (2, 2, 1)]:
            result = self.preview(**args, max_advance_quotes=ahead)
            self.assertEqual(result["stats"]["advance_quotes"], checks)
            self.assertEqual(result["plans"][0]["cost"], best)
        normal = self.preview(**args, max_work=105)
        direct = self.preview(**args, max_work=105, max_advance_quotes=0)
        self.assertEqual(normal["plans"][0]["cost"], 8)
        self.assertEqual(direct["plans"][0]["cost"], 4)
        self.assertLess(direct["stats"]["action_cost_calls"], normal["stats"]["action_cost_calls"])

    def test_advance_limit_in_session(self):
        for value in (False, -1, 0.5):
            with self.assertRaises(ValueError):
                self.preview(max_advance_quotes=value)
            with self.assertRaises(ValueError):
                inverse.Agent(self.db, self.app, max_advance_quotes=value)
        host = inverse.Agent(self.db, self.app, max_advance_quotes=1)
        prop = host.tools()[1]["parameters"]["properties"]["max_advance_quotes"]
        self.assertEqual((prop["minimum"], prop["maximum"]), (0, 1))
        with self.assertRaises(ValueError):
            host.call("inverse_preview", REQUEST | {"max_advance_quotes": 2})
        r = host.call("inverse_preview", REQUEST | {"max_advance_quotes": 0})
        self.assertEqual(r["bounds"]["max_advance_quotes"], 0)

    def test_empty_path_and_baseline_only(self):
        for cap, status in [(2, "unknown"), (3, "unknown"), (4, "found")]:
            r = self.preview(target={"approved": False}, max_steps=0, max_work=cap)
            self.assertEqual(r["status"], status)
            self.assertEqual(r["exhaustive"], cap == 4)
        r = self.preview(max_steps=0, max_work=2)
        self.assertEqual(r["status"], "unreachable")
        self.assertEqual(r["stats"]["work"], 2)

    def test_fallback_eviction_refusals_and_interruptions_at_every_call_kind(self):
        original = self.preview(strategy="breadth")
        for entries, size in [(0, 80000), (1, 80000), (10, 1)]:
            with (
                patch.object(Prefixes, "max_entries", entries),
                patch.object(Prefixes, "max_bytes", size),
            ):
                full = self.preview(strategy="breadth")
                self.assertEqual(original["plans"], full["plans"])
                self.assertGreater(full["stats"]["prefix_executions"], 0)
                for cap in range(2, full["stats"]["work"] + 10, 13):
                    r = self.preview(max_work=cap, max_observations=12)
                    self.assertLessEqual(r["stats"]["output_reads"], 12)
                    if not r["plans"]:
                        self.assertEqual(r["status"], "unknown")

    def test_agent_host_controls_prices_and_limit(self):
        rates = dict(RATES)
        host = inverse.Agent(self.db, self.app, max_work=600, work_costs=rates, allow_apply=True)
        rates["observe"] = 1
        prop = host.tools()[1]["parameters"]["properties"]["max_work"]
        self.assertEqual((prop["minimum"], prop["maximum"]), (2, 600))
        for invalid in [{"max_work": 601}, {"work_costs": {}}, {"max_work": 1}]:
            with self.assertRaises(ValueError):
                host.call("inverse_preview", REQUEST | invalid)
        result = json.loads(json.dumps(host.call("inverse_preview", REQUEST)))
        self.assertEqual(result["bounds"]["work_costs"], RATES)
        self.assertEqual(result["bounds"]["max_work"], 600)
        self.assertTrue(result["plans"])
        self.assertEqual(self.db.execute("SELECT n FROM desk").fetchone()[0], 0)
        chosen = result["plans"][-1]
        receipt = host.call("inverse_apply", {"plan_id": chosen["id"]})
        self.assertEqual(receipt["cost"], chosen["cost"])

    def test_budget_spent_on_first_menu_needs_no_extra_copies(self):
        with patch("inverse._store.sql.connect", wraps=sqlite3.connect) as connect:
            result = self.preview(max_evaluations=3)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["stop"], "budget")
        self.assertEqual(connect.call_count, 2)  # frozen source and one working copy

    def test_invalid_rates_fail_before_first_callback(self):
        for invalid in [True, 2.5, 0, -3, 1]:
            with self.assertRaises(ValueError):
                self.preview(max_work=invalid)
        for invalid in [[], {"bad": 1}, {"apply": True}, {"observe": 0}, {"actions": 1.5}]:
            with self.assertRaises(ValueError):
                self.preview(work_costs=invalid)
        self.assertFalse(self.app.calls)

    def test_wal_database_with_nondefault_pages_rows_and_trigger(self):
        with tempfile.TemporaryDirectory() as folder:
            db = sqlite3.connect(Path(folder) / "hall.db")
            try:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA page_size=8192")
                db.execute("PRAGMA journal_mode=WAL")
                app = Gate(db)
                db.executescript("""
                    CREATE TABLE trail(i INTEGER PRIMARY KEY AUTOINCREMENT, n INT);
                    CREATE TRIGGER log AFTER UPDATE ON desk BEGIN
                    INSERT INTO trail(n) VALUES (new.n); END;
                """)
                result = inverse.preview(db, app, **REQUEST, max_work=1000)
                self.assertGreater(result["stats"]["prefix_cache_hits"], 0)
                self.assertEqual(db.execute("SELECT count(*) FROM trail").fetchone()[0], 0)
                plan = result["plans"][0]
                inverse.apply(db, app, plan)
                self.assertEqual(
                    [r[0] for r in db.execute("SELECT n FROM trail ORDER BY i")], [1, 2, 3]
                )
            finally:
                db.close()


class TwoBudgets(unittest.TestCase):
    def test_selection_against_all_subset_pairs(self):
        rng = Random(7216)
        for _ in range(250):
            ranked = [
                SimpleNamespace(group=rng.randrange(4), reads=rng.randrange(1, 7), rank=i)
                for i in range(rng.randrange(9))
            ]
            limit = rng.randrange(1, 6)
            subsets = [
                s
                for n in range(limit + 1)
                for s in itertools.combinations(ranked, n)
                if len({h.group for h in s}) == n
            ]

            def order(s):
                return s[0].rank if s else 100, -len(s), tuple(h.rank for h in s)

            ideal = min(subsets, key=order)
            for reads in (None, 0, 3, 8, 14):
                meter = Work(rng.randint(2, 420), RATES, True)
                eligible = [
                    s
                    for s in subsets
                    if (reads is None or sum(h.reads for h in s) <= reads)
                    and sum(2 + (h.reads - 1) * 31 for h in s) <= meter.cap - 2
                ]
                chosen, complete = select(ranked, limit, reads, meter)
                self.assertEqual(tuple(chosen), min(eligible, key=order))
                self.assertEqual(complete, tuple(chosen) == ideal)
