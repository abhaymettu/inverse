"""Bounded, priced searches. Every route and verification uses the public adapter."""

import sqlite3
import unittest

import inverse


class Routes:
    """Multiple ordinary routes to a delivery zone, some with a temporary detour."""

    def __init__(self, db, routes):
        db.executescript("""
            CREATE TABLE location(id INTEGER);
            INSERT INTO location VALUES(0);
            CREATE TABLE link(src INTEGER, line TEXT, dst INTEGER, fare INTEGER);
        """)
        db.executemany("INSERT INTO link VALUES(?,?,?,?)", routes)
        db.commit()
        self.reads = []
        self.quotes = []
        self.executions = 0

    def actions(self, db):
        for (line,) in db.execute("SELECT line FROM link JOIN location ON id=src"):
            yield {"line": line}

    def apply(self, db, action):
        self.executions += 1
        db.execute(
            "UPDATE location SET id=(SELECT dst FROM link WHERE src=id AND line=:line)", action
        )

    def action_cost(self, db, action):
        src, fare = db.execute(
            "SELECT src,fare FROM link JOIN location ON id=src WHERE line=:line", action
        ).fetchone()
        self.quotes.append((src, action["line"], fare))
        return fare

    def observe(self, db):
        (loc,) = db.execute("SELECT id FROM location").fetchone()
        self.reads.append(loc)
        return {"zone": loc // 10, "stop": loc, "detour": loc == 2}


class AffordableRoutes(unittest.TestCase):
    def search(self, routes, cap, **options):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.app = Routes(self.db, routes)
        original = self.db.serialize()
        req = {
            "action_costs": "app",
            "target": {"zone": 1},
            "distinct_by": ["stop"],
            "minimize": {},
            "max_observations": cap,
            "limit": 2,
        }
        r = inverse.preview(self.db, self.app, **(req | options))
        s = r["stats"]
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.db.serialize(), original)
        self.assertEqual(len(self.app.reads), s["output_reads"])
        self.assertLessEqual(s["output_reads"], cap)
        self.assertEqual(s["replay_reads"], sum(len(p["actions"]) + 1 for p in r["plans"]))
        self.assertEqual(s["action_executions"], self.app.executions)
        self.assertEqual(s["action_cost_calls"], len(self.app.quotes))
        self.assertLessEqual(s.get("advance_quotes", 0), min(cap, r["bounds"]["max_evaluations"]))
        self.assertLessEqual(s["evaluations"], r["bounds"]["max_evaluations"])
        return r

    def test_no_change_of_order_before_the_first_affordable_witness(self):
        routes = [(0, "a", 10, 9), (0, "b", 3, 0)]
        r = self.search(routes, 4)
        self.assertEqual(r["plans"][0]["cost"], 9)
        self.assertEqual(self.app.reads, [0, 10, 0, 10])
        late = [(0, str(i), i + 1, 9 - i) for i in range(10)]
        self.assertEqual(self.search(late, 12)["status"], "unknown")
        r = self.search(late, 13)
        self.assertEqual(r["plans"][0]["actions"], [{"line": "9"}])
        self.assertTrue(r["exhaustive"])
        self.assertEqual(r["stats"]["advance_quotes"], 0)

    def test_cheaper_alias_after_a_blocked_read_is_still_replayed(self):
        routes = [(0, "a", 10, 8), (0, "b", 3, 0), (0, "c", 10, 1)]
        r = self.search(routes, 4, max_steps=1)
        self.assertEqual([p["cost"] for p in r["plans"]], [1])
        self.assertEqual(r["plans"][0]["actions"], [{"line": "c"}])
        self.assertEqual(r["stop"], "observations")
        self.assertFalse(r["exhaustive"])
        self.assertEqual(self.app.reads, [0, 10, 0, 10])
        self.assertEqual(r["stats"]["observation_cache_hits"], 1)
        self.assertEqual(self.app.quotes, [(0, "a", 8), (0, "b", 0), (0, "c", 1), (0, "c", 1)])
        self.assertEqual(self.search(routes, 4, strategy="breadth")["plans"][0]["cost"], 8)

    def test_quote_in_the_correct_parent_and_recheck_on_apply(self):
        routes = [(0, "a", 10, 7), (0, "b", 3, 7), (0, "c", 2, 0), (2, "a", 11, 1)]
        r = self.search(routes, 7, minimize={"detour": 100}, max_cost=8)
        (plan,) = r["plans"]
        self.assertEqual(plan["cost"], 1)
        self.assertEqual(plan["actions"], [{"line": "c"}, {"line": "a"}])
        self.assertEqual(self.app.quotes.count((2, "a", 1)), 2)
        self.assertTrue(plan["steps"][0]["effects"]["detour"]["after"])
        original = self.db.serialize()
        quote = self.app.action_cost
        self.app.action_cost = lambda db, a: quote(db, a) + int(a["line"] == "a")
        with self.assertRaisesRegex(inverse.StalePlan, "different cost"):
            inverse.apply(self.db, self.app, plan)
        self.assertEqual(self.db.serialize(), original)
        self.app.action_cost = quote
        self.assertEqual(inverse.apply(self.db, self.app, plan)["cost"], 1)
        self.assertEqual(self.app.observe(self.db)["stop"], 11)

    def test_late_shortcut_may_buy_a_cheaper_choice_or_displace_an_alternative(self):
        routes = [
            (0, "a", 1, 0),
            (0, "b", 2, 1),
            (1, "advance", 3, 0),
            (3, "blue", 11, 9),
            (3, "red", 10, 8),
        ]
        hit = self.search(routes + [(2, "other", 10, 0)], 14)
        self.assertEqual([p["cost"] for p in hit["plans"]], [1, 9])
        self.assertTrue(hit["exhaustive"])
        miss = self.search(routes + [(2, "other", 5, 0)], 14)
        self.assertEqual([p["cost"] for p in miss["plans"]], [8])
        self.assertFalse(miss["exhaustive"])
        self.assertEqual(miss["stop"], "observations")

    def test_small_budgets_do_not_quote_a_whole_wide_menu(self):
        routes = [(0, "a", 10, 8)] + [(0, f"b{i:03}", 3, 0) for i in range(100)]
        for cap, edges in [(4, 100), (50, 2), (4, 1)]:
            r = self.search(routes, cap, max_evaluations=edges)
            self.assertEqual(r["plans"][0]["cost"], 8)
            self.assertLessEqual(len(self.app.quotes), 2 + min(cap, edges - 1))
            self.assertFalse(r["exhaustive"])

    def test_an_observed_preservation_failure_only_changes_priority(self):
        routes = [(0, "a", 10, 9), (0, "b", 2, 1), (0, "c", 3, 0), (3, "b", 11, 1)]
        r = self.search(routes, 10, max_steps=2, preserve=["detour"])
        self.assertEqual(r["stats"]["preservation_failures"], 1)
        self.assertEqual([p["cost"] for p in r["plans"]], [1, 9])
        self.assertTrue(r["exhaustive"])

    def test_full_fixed_target_cost_stops_repricing_without_pruning(self):
        routes = [(0, "a", 10, 0), (0, "b", 11, 1), (0, "c", 12, 2)]
        r = self.search(routes, 7, minimize={"zone": {"per_unit": 4}})
        self.assertEqual([p["cost"] for p in r["plans"]], [4, 5])
        self.assertEqual(r["stats"]["advance_quotes"], 0)
        self.assertEqual(r["stats"]["solutions"], 2)
        self.assertFalse(r["exhaustive"])

    def test_static_costs_get_the_same_chance_without_calling_the_adapter(self):
        routes = [(0, "a", 10, 0), (0, "b", 1, 0), (0, "c", 11, 0)]
        rules = [{"match": {"line": "a"}, "cost": 9}, {"match": {"line": "b"}, "cost": 5}]
        r = self.search(routes, 5, action_costs=rules)
        self.assertEqual([p["cost"] for p in r["plans"]], [0])
        self.assertGreater(r["stats"]["advance_quotes"], 0)
        self.assertEqual(self.app.quotes, [])
