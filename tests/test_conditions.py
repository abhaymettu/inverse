import json
import sqlite3
import unittest

import inverse
from inverse.examples import schedule, shop


class Routing:
    """A short costly route, a longer cheap route and a temporary capacity dip."""

    def __init__(self, db):
        db.executescript("""
          CREATE TABLE line(mode TEXT, batch INTEGER, spare INTEGER, fee INTEGER);
          INSERT INTO line VALUES ('idle', 0, 6, 0);
          CREATE TABLE log(id INTEGER PRIMARY KEY, event TEXT);
        """)
        self.calls = self.reads = 0
        self.fault = None

    def observe(self, db):
        self.reads += 1
        mode, batch, spare, fee = db.execute("SELECT * FROM line").fetchone()
        return {"output": batch * 2, "capacity": spare * 2, "fee": fee, "running": mode == "run"}

    def actions(self, db):
        mode = db.execute("SELECT mode FROM line").fetchone()[0]
        if mode == "idle":
            yield {"op": "immediate"}
            yield {"op": "stage"}
        if mode == "staged" and self.fault != "permission":
            yield {"op": "release"}

    def apply(self, db, action):
        self.calls += 1
        op = action["op"]
        db.execute("INSERT INTO log(event) VALUES (?)", (op,))
        next_line = {
            "immediate": ("run", 5, 6, 2),
            "stage": ("staged", 3, 2, 0),
            "release": ("run", 6, 6, 0),
        }[op]
        db.execute("UPDATE line SET mode=?, batch=?, spare=?, fee=?", next_line)
        if op == "release" and self.fault == "raise":
            raise RuntimeError("failed after write")
        if op == "stage" and self.fault == "dip":
            db.execute("UPDATE line SET spare=0")
        if op == "release" and self.fault == "still qualifies":
            db.execute("UPDATE line SET batch=5")


WITHIN = {"field": "output", "op": "<=", "other": "capacity"}
DEMAND = [{"field": "output", "op": ">=", "value": 10}, WITHIN]
FEES = {"fee": 7}


class ConditionTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.app = Routing(self.db)

    def run_preview(self, **kwargs):
        return inverse.preview(self.db, self.app, **({"where": DEMAND, "minimize": FEES} | kwargs))

    def test_final_vs_stepwise_and_cost_depth_frontier(self):
        for strategy in ["guided", "breadth"]:
            r = self.run_preview(strategy=strategy)
            self.assertTrue(r["exhaustive"])
            self.assertEqual(r["frontier"], [{"steps": 1, "cost": 7}, {"steps": 2, "cost": 0}])
            self.assertEqual([p["cost"] for p in r["plans"]], [0, 7])
            self.assertEqual(r["plans"][0]["steps"][0]["effects"]["capacity"]["after"], 4)
            self.assertEqual(r["plans"][0]["version"], 2)
            safe = self.run_preview(strategy=strategy, always=[WITHIN])
            self.assertEqual(safe["frontier"], [{"steps": 1, "cost": 7}])
            self.assertEqual(safe["obstacles"], {"always[0] failed": 1})
            self.assertEqual(self.run_preview(limit=1)["frontier"], r["frontier"])
            impossible = self.run_preview(always=[WITHIN], preserve=["fee"])
            self.assertEqual(impossible["status"], "unreachable")
        inverse.apply(self.db, self.app, r["plans"][0])
        self.assertEqual(self.app.observe(self.db)["output"], 12)

    def test_a_cheaper_discovery_must_still_fit_the_replay_budget(self):
        r = self.run_preview(max_observations=6, limit=1)
        self.assertEqual(r["stats"]["output_reads"], 6)
        self.assertEqual(r["frontier"], [{"steps": 1, "cost": 7}, {"steps": 2, "cost": 0}])
        self.assertEqual([p["cost"] for p in r["plans"]], [7])
        self.assertFalse(r["exhaustive"])
        self.assertEqual(r["stop"], "observations")
        self.assertEqual(self.run_preview(max_observations=7, limit=1)["plans"][0]["cost"], 0)

    def test_conjunction_range_and_weighted_cross_field_relation(self):
        where = DEMAND + [
            {"field": "output", "op": "<", "value": 12},
            {"terms": {"capacity": 1, "output": -1}, "op": "==", "value": 2},
            {"terms": {"fee": 5}, "op": ">=", "other": "output"},
            {"field": "running", "op": "!=", "value": False},
        ]
        r = self.run_preview(where=where, target={"running": True})
        self.assertEqual(r["frontier"], [{"steps": 1, "cost": 7}])
        self.assertEqual(
            self.run_preview(where=where, target={"running": False})["status"], "unreachable"
        )
        self.assertEqual(
            self.run_preview(where=where, always=[{"field": "output", "op": ">", "value": 0}])[
                "stats"
            ]["evaluations"],
            0,
        )

    def test_stale_and_replay_bypass_cache(self):
        p = self.run_preview(always=[{"field": "capacity", "op": ">=", "value": 4}])["plans"][0]
        original = list(self.db.iterdump())
        for failure in ("permission", "still qualifies", "raise", "dip"):
            self.app.fault = failure
            expected = RuntimeError if failure == "raise" else inverse.StalePlan
            with self.subTest(failure=failure), self.assertRaises(expected):
                inverse.apply(self.db, self.app, p)
            self.assertEqual(original, list(self.db.iterdump()))
        self.app.fault = None
        self.db.execute("INSERT INTO log(event) VALUES ('external')")
        self.db.commit()
        with self.assertRaises(inverse.StalePlan):
            inverse.apply(self.db, self.app, p)

    def test_dates_and_exact_object_target(self):
        with sqlite3.connect(":memory:") as db:
            self.addCleanup(db.close)
            schedule.seed(db)
            old = schedule.observe(db)
            r = inverse.preview(
                db,
                schedule,
                target={"estimates": old["estimates"]},
                where=[
                    {"field": "project_end", "op": "<=", "value": "2027-02-19"},
                    {"field": "finish.ingest", "op": "<", "other": "finish.release"},
                ],
                preserve=["team", "leave", "other_commitments"],
                max_steps=2,
            )
            self.assertTrue(r["exhaustive"])
            self.assertEqual(r["stats"]["solutions"], 4)

    def test_exact_decimal_and_large_integer_terms(self):
        n = 10**40
        self.app.observe = lambda db: {"a": n + 1, "b": n, "c": 0.3}
        result = self.run_preview(
            where=[
                {"terms": {"a": 0.3, "b": -0.3}, "op": "==", "other": "c"},
                {"field": "b", "op": "<", "other": "a"},
            ],
            minimize={},
            max_steps=0,
        )
        self.assertEqual(result["status"], "found")

    def test_malformed_predicates(self):
        for bad in (
            None,
            "bad",
            {},
            {"field": "fee", "op": "xor", "value": 3},
            {"field": "output", "op": ">", "value": True},
            {"field": "running", "op": "<=", "other": "output"},
            {"field": "unknown", "op": ">", "value": 1},
            WITHIN | {"value": 1},
            WITHIN | {"terms": {"output": 1}},
            {"terms": {}, "op": "==", "value": 1},
            {"terms": {"fee": False}, "op": "==", "value": 0},
            {"terms": {"fee": 1}, "op": "==", "value": "2027-01-01"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.run_preview(where=[bad])
        with self.assertRaises(ValueError):
            self.run_preview(where=[], always=[WITHIN])
        for cap in (False, 0, -1, 1.2):
            with self.assertRaises(ValueError):
                self.run_preview(max_observations=cap)

    def test_tool_bounds_and_json_round_trip(self):
        host = inverse.Agent(self.db, self.app, allow_apply=True, max_observations=10)
        schema = json.loads(json.dumps(host.tools()))[1]["parameters"]
        self.assertEqual(schema["properties"]["max_observations"]["maximum"], 10)
        with self.assertRaises(ValueError):
            host.call("inverse_preview", {"where": DEMAND, "max_observations": 11})
        with self.assertRaises(ValueError):
            host.call("inverse_preview", {"where": DEMAND, "max_observations": None})
        r = host.call("inverse_preview", {"where": DEMAND, "always": [WITHIN]})
        self.assertEqual(r["bounds"]["max_observations"], 10)
        self.assertEqual(
            host.call("inverse_apply", {"plan_id": r["plans"][0]["id"]})["status"], "applied"
        )

    def test_legacy_plan_shape_and_nested_value(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        shop.seed(db)
        p = inverse.preview(db, shop, target={"total_cents": 5500}, max_steps=1)["plans"][0]
        self.assertEqual(p["version"], 1)
        self.assertEqual(set(p["request"]), {"target", "preserve", "minimize"})
        view = shop.observe(db)
        result = inverse.preview(
            db,
            shop,
            where=[{"field": "available", "op": "==", "value": view["available"]}],
            max_steps=0,
        )
        self.assertEqual(result["status"], "found")
