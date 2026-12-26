import sqlite3
import unittest
from itertools import combinations
from random import Random
from types import SimpleNamespace

import inverse
from inverse._selection import select


class Desk:
    """A lighting desk with preset buttons and a cheaper two-press route to blue."""

    def __init__(self, db):
        self.reads, self.quotes, self.executions = [], 0, 0
        db.executescript("""
            CREATE TABLE desk(cue INTEGER);
            INSERT INTO desk VALUES(0);
            CREATE TABLE cues(id INTEGER PRIMARY KEY, pattern TEXT, gain INTEGER);
            INSERT INTO cues VALUES
                (0,'off',0), (1,'red',4), (2,'blue',4), (3,'green',4),
                (4,'off',1), (5,'violet',4);
            CREATE TABLE buttons(src INTEGER, button TEXT, dst INTEGER, wear INTEGER);
            INSERT INTO buttons VALUES
                (0,'a',1,0), (0,'b',2,6), (0,'c',3,8), (0,'d',4,0),
                (4,'e',2,1), (4,'f',5,2);
        """)

    def observe(self, db):
        cue, pattern, power = db.execute(
            "SELECT id, pattern, gain*2 FROM cues JOIN desk ON cue=id"
        ).fetchone()
        self.reads.append(cue)
        return {"pattern": pattern, "power": power}

    def actions(self, db):
        for (button,) in db.execute("SELECT button FROM buttons JOIN desk ON cue=src"):
            yield {"press": button}

    def action_cost(self, db, action):
        self.quotes += 1
        return db.execute(
            "SELECT wear FROM buttons JOIN desk ON cue=src WHERE button=:press", action
        ).fetchone()[0]

    def apply(self, db, action):
        self.executions += 1
        db.execute(
            "UPDATE desk SET cue=(SELECT dst FROM buttons WHERE src=cue AND button=:press)",
            action,
        )


REQUEST = {
    "target": {"power": 8},
    "action_costs": "app",
    "minimize": {},
    "distinct_by": ["pattern"],
    "max_steps": 2,
}


class ChoiceTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.app = Desk(self.db)

    def preview(self, cap, **options):
        self.app.reads.clear()
        self.app.quotes = self.app.executions = 0
        r = inverse.preview(self.db, self.app, max_observations=cap, **(REQUEST | options))
        stats = r["stats"]
        self.assertEqual(self.app.quotes, stats["action_cost_calls"])
        self.assertEqual(self.app.executions, stats["action_executions"])
        self.assertEqual(stats["output_reads"], len(self.app.reads))
        self.assertLessEqual(len(self.app.reads), cap)
        self.assertEqual(stats["replay_reads"], sum(1 + len(p["actions"]) for p in r["plans"]))
        self.assertEqual(stats["output_reads"], stats["search_reads"] + stats["replay_reads"])
        self.assertEqual(self.db.execute("SELECT cue FROM desk").fetchone()[0], 0)
        self.assertFalse(self.db.in_transaction)
        return r

    def test_shorter_witness_for_same_state_buys_another_choice(self):
        for strategy in ("guided", "breadth"):
            for cap, costs in [(11, [0, 6, 8]), (12, [0, 1, 8]), (13, [0, 1, 8]), (14, [0, 1, 2])]:
                with self.subTest(strategy=strategy, cap=cap):
                    r = self.preview(cap, strategy=strategy)
                    self.assertEqual([p["cost"] for p in r["plans"]], costs)
                    self.assertEqual(r["exhaustive"], cap == 14)
                    self.assertEqual(r["stop"], "exhausted" if cap == 14 else "observations")
                    self.assertEqual(r["stats"]["observation_cache_hits"], 1)
                    self.assertEqual(r["plans"][1]["choice"], {"pattern": "blue"})
                    if cap == 11:
                        self.assertEqual(self.app.reads, [0, 1, 2, 3, 4, 0, 1, 0, 2, 0, 3])
                    if cap == 13:
                        # Every edge was searched, but violet was too long to verify.
                        self.assertEqual(r["stats"]["solutions"], 4)
                        self.assertEqual(r["stats"]["evaluations"], 6)

    def test_cheapest_affordable_first_even_when_two_costlier_plans_fit(self):
        self.db.execute("UPDATE buttons SET wear=5 WHERE button='a'")
        self.db.commit()
        r = self.preview(9, max_evaluations=5, limit=2)
        self.assertEqual([p["cost"] for p in r["plans"]], [1])
        self.assertEqual(r["stats"]["replay_reads"], 3)
        self.assertFalse(r["exhaustive"])
        self.assertEqual(self.preview(9, max_evaluations=5, limit=1)["plans"], r["plans"])

    def test_reserve_only_eligible_distinct_groups(self):
        self.db.executescript("""
            UPDATE cues SET pattern='red' WHERE id IN (2,3);
            UPDATE cues SET gain=4, pattern='gold' WHERE id=4;
        """)
        r = self.preview(9, max_steps=1)
        self.assertTrue(r["exhaustive"])
        self.assertEqual(r["stats"]["solutions"], 4)
        self.assertEqual([p["choice"]["pattern"] for p in r["plans"]], ["red", "gold"])
        self.assertEqual(self.app.reads, [0, 1, 2, 3, 4, 0, 1, 0, 4])
        r = self.preview(9, max_steps=1, distinct_by=None)
        self.assertFalse(r["exhaustive"])
        self.assertEqual(len(r["plans"]), 2)

    def test_first_solution_at_last_possible_read(self):
        self.db.executescript("""
            UPDATE cues SET gain=0 WHERE id IN (1,2,3);
            UPDATE cues SET gain=4 WHERE id=4;
        """)
        r = self.preview(7, max_steps=1, limit=1000000)
        self.assertTrue(r["exhaustive"])
        self.assertEqual(self.app.reads, [0, 1, 2, 3, 4, 0, 4])
        self.assertEqual(self.preview(6, max_steps=1)["status"], "unknown")
        self.assertEqual(
            self.preview(5, target={"power": -1}, max_steps=1)["status"], "unreachable"
        )

    def test_noop_and_first_change_need_separate_verifications(self):
        r = self.preview(6, target=None, where=[{"field": "power", "op": ">=", "value": 0}])
        self.assertEqual([p["actions"] for p in r["plans"]], [[], [{"press": "a"}]])
        self.assertEqual(self.app.reads, [0, 1, 2, 0, 0, 1])
        self.assertFalse(r["exhaustive"])

    def test_discard_ineligible_hits_before_budgeting(self):
        r = self.preview(9, max_cost=6, always=[{"field": "pattern", "op": "!=", "value": "red"}])
        self.assertEqual([p["cost"] for p in r["plans"]], [1])
        self.assertEqual(r["stats"]["preservation_failures"], 1)
        self.assertEqual(r["stats"]["cost_pruned"], 1)
        self.assertFalse(r["exhaustive"])

    def test_agent_can_apply_a_nonfirst_choice_and_stale_selection_still_rolls_back(self):
        host = inverse.Agent(self.db, self.app, allow_apply=True, max_observations=12)
        r = host.call("inverse_preview", REQUEST)
        self.assertEqual(len(self.app.reads), 12)
        choice = r["plans"][1]
        self.assertEqual([step["action_cost"] for step in choice["steps"]], [0, 1])
        quote = self.app.action_cost
        self.app.action_cost = lambda db, a: quote(db, a) + int(a["press"] == "e")
        with self.assertRaisesRegex(inverse.StalePlan, "different cost"):
            host.call("inverse_apply", {"plan_id": choice["id"]})
        self.assertEqual(self.db.execute("SELECT cue FROM desk").fetchone()[0], 0)
        self.app.action_cost = quote
        fresh = host.call("inverse_preview", REQUEST)
        selected = fresh["plans"][2]
        receipt = host.call("inverse_apply", {"plan_id": selected["id"]})
        self.assertEqual(receipt["choice"], {"pattern": "green"})
        self.assertEqual(self.app.observe(self.db), {"pattern": "green", "power": 8})

    def test_second_replay_cannot_use_search_or_first_replay_as_evidence(self):
        observe = self.app.observe

        def inconsistent(db):
            result = observe(db)
            if len(self.app.reads) == 9:
                result["pattern"] = "orange"
            return result

        self.app.observe = inconsistent
        with self.assertRaisesRegex(inverse.AdapterError, "step 1"):
            self.preview(11)
        self.assertEqual(self.app.reads, [0, 1, 2, 3, 4, 0, 1, 0, 2])
        self.assertEqual(self.db.execute("SELECT cue FROM desk").fetchone()[0], 0)


class SelectionTests(unittest.TestCase):
    def test_against_all_distinct_subsets(self):
        rng = Random(86402)
        for _ in range(250):
            ranked = [
                SimpleNamespace(rank=i, group=rng.randrange(5), reads=rng.randrange(1, 8))
                for i in range(rng.randrange(10))
            ]
            limit = rng.randrange(1, 6)
            subsets = [
                s
                for n in range(limit + 1)
                for s in combinations(ranked, n)
                if len({h.group for h in s}) == n
            ]

            def preference(s):
                ranks = tuple(h.rank for h in s)
                return ranks[0] if s else float("inf"), -len(s), ranks

            ideal = min(subsets, key=preference)
            for cap in [0, 1, 3, 6, 10, 20, 100]:
                affordable = [s for s in subsets if sum(h.reads for h in s) <= cap]
                expected = min(affordable, key=preference)
                chosen, complete = select(ranked, limit, cap)
                self.assertEqual(tuple(chosen), expected)
                self.assertEqual(complete, expected == ideal)
