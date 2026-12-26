import sqlite3
import unittest

import inverse


class Counter:
    """Different visible plateaus share a display. Only one permits the final step."""

    def __init__(self, db):
        db.executescript("CREATE TABLE state(n INTEGER); INSERT INTO state VALUES(0);")
        self.reads = []
        self.operations = 0

    def current(self, db):
        return db.execute("SELECT n FROM state").fetchone()[0]

    def observe(self, db):
        n = self.current(db)
        self.reads.append(n)
        return {"display": n // 3, "ceiling": 1}

    def actions(self, db):
        n = self.current(db)
        if n < 2:
            yield {"key": "a", "set": n + 1}
            yield {"key": "b", "set": n + 1}
            yield {"key": "c", "set": 0}
        if n == 2:
            yield {"key": "last", "set": 3}

    def apply(self, db, action):
        self.operations += 1
        db.execute("UPDATE state SET n=?", (action["set"],))


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.app = Counter(self.db)

    def request(self, **kwargs):
        self.app.reads.clear()
        self.app.operations = 0
        out = inverse.preview(
            self.db,
            self.app,
            where=[{"field": "display", "op": ">=", "other": "ceiling"}],
            **kwargs,
        )
        stats = out["stats"]
        self.assertEqual(stats["output_reads"], len(self.app.reads))
        self.assertEqual(stats["output_reads"], stats["search_reads"] + stats["replay_reads"])
        self.assertEqual(stats["action_executions"], self.app.operations)
        self.assertEqual(self.app.current(self.db), 0)
        return out

    def test_cache_by_state_and_independent_replay_and_apply(self):
        for strategy in ("guided", "breadth"):
            result = self.request(strategy=strategy, max_observations=8)
            self.assertTrue(result["exhaustive"])
            self.assertEqual(result["stats"]["observation_cache_hits"], 4)
            self.assertEqual(self.app.reads, [0, 1, 2, 3] * 2)
            with self.subTest(scope="second preview"):
                self.request(max_steps=1)
                self.assertEqual(self.app.reads, [0, 1])
        self.app.reads.clear()
        inverse.apply(self.db, self.app, result["plans"][0])
        self.assertEqual(self.app.reads, [0, 1, 2, 3])

    def test_observation_cap_includes_full_replay(self):
        for cap in range(1, 8):
            with self.subTest(cap=cap):
                r = self.request(max_observations=cap)
                self.assertLessEqual(len(self.app.reads), cap)
                self.assertEqual(r["status"], "unknown")
                self.assertFalse(r["exhaustive"])
                self.assertEqual(r["stop"], "observations")
                self.assertFalse(r["plans"])
        self.assertEqual(self.request(max_observations=8)["status"], "found")

    def test_no_extra_reads_needed_to_certify_a_plateau(self):
        r = self.request(max_steps=2, max_observations=3)
        self.assertTrue(r["exhaustive"])
        self.assertEqual(r["status"], "unreachable")
        self.assertEqual(self.app.reads, [0, 1, 2])

    def test_reserve_best_replay_instead_of_spending_every_read(self):
        self.app.actions = lambda db: [{"set": n} for n in [3, 4, 5]]
        r = self.request(max_steps=1, max_observations=4)
        self.assertEqual(r["status"], "found")
        self.assertFalse(r["exhaustive"])
        self.assertEqual(self.app.reads, [0, 3, 0, 3])
        self.assertEqual(len(r["plans"]), 1)
        r = self.request(max_steps=1, max_observations=8)
        self.assertEqual(len(r["plans"]), 2)
        self.assertFalse(r["exhaustive"])
        self.assertEqual(r["stop"], "observations")

    def test_action_order_matters_even_when_both_singletons_look_identical(self):
        self.db.execute("UPDATE state SET n=1")
        self.db.commit()
        self.app.observe = lambda db: {"output": self.app.current(db) // 10}
        self.app.actions = lambda db: [{"op": "double"}, {"op": "add-five"}]

        def modify(db, action):
            if action["op"] == "double":
                db.execute("UPDATE state SET n=n*2")
            else:
                db.execute("UPDATE state SET n=n+5")

        self.app.apply = modify
        for strategy in ("guided", "breadth"):
            result = inverse.preview(
                self.db,
                self.app,
                strategy=strategy,
                max_steps=2,
                where=[{"field": "output", "op": ">=", "value": 1}],
            )
            ends = [p["actions"] for p in result["plans"]]
            self.assertEqual(
                ends,
                [
                    [{"op": "add-five"}, {"op": "add-five"}],
                    [{"op": "add-five"}, {"op": "double"}],
                ],
            )
            self.assertTrue(result["exhaustive"])

    def test_fresh_verification_required_even_for_empty_plan(self):
        request = {"target": {"display": 0}, "max_steps": 0}
        for cap, expected in ((1, "unknown"), (2, "found")):
            result = inverse.preview(self.db, self.app, **request, max_observations=cap)
            self.assertEqual(result["status"], expected)
            self.assertEqual(result["stats"]["output_reads"], cap)
            self.assertEqual(result["frontier"], [{"steps": 0, "cost": 0}])
            self.assertEqual(result["exhaustive"], cap == 2)

    def test_missing_operand_never_satisfies_not_equal(self):
        self.app.observe = lambda db: {"x": 0} if self.app.current(db) == 0 else {}
        r = inverse.preview(self.db, self.app, where=[{"field": "x", "op": "!=", "value": 0}])
        self.assertEqual(r["status"], "unreachable")

    def test_intermediate_drift_cannot_hide_behind_a_matching_final_view(self):
        real = self.app.observe

        def broken(db):
            view = real(db)
            if len(self.app.reads) == 6:
                view["display"] = -2
            return view

        self.app.observe = broken
        with self.assertRaisesRegex(inverse.AdapterError, "step 1"):
            self.request()
        self.assertEqual(self.app.current(self.db), 0)

    def test_varying_observer_detected_by_fresh_replay(self):
        real = self.app.observe

        def broken(db):
            view = real(db)
            if len(self.app.reads) > 4:
                view["ceiling"] = 2
            return view

        self.app.observe = broken
        with self.assertRaises(inverse.StalePlan):
            self.request()
        self.assertEqual(self.app.current(self.db), 0)
