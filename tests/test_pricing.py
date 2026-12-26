import json
import sqlite3
import unittest

import inverse
from inverse.examples import schedule, shop


class Repairs:
    """Expedite or wait for a visit. Certification requires a working device."""

    def __init__(self, db):
        self.reads = self.quotes = self.executions = 0
        self.adjust = {}
        db.executescript("""
            CREATE TABLE device(stage INTEGER);
            INSERT INTO device VALUES (0);
            CREATE TABLE service(stage INTEGER, op TEXT, next INTEGER, price INTEGER);
            INSERT INTO service VALUES
                (0,'a-premium',2,11), (0,'book',1,1), (0,'fast',2,9),
                (1,'cancel',0,0), (1,'visit',2,1), (1,'wait',1,0),
                (2,'certify',3,2), (2,'reset',0,0), (3,'reset',0,0);
        """)

    def observe(self, db):
        self.reads += 1
        n = db.execute("SELECT stage FROM device").fetchone()[0]
        return {"working": n >= 2, "certified": n == 3, "in_use": 7 if n == 1 else 0}

    def actions(self, db):
        for (op,) in db.execute("SELECT op FROM service JOIN device USING(stage) ORDER BY op"):
            yield {"op": op}

    def action_cost(self, db, action):
        self.quotes += 1
        base = db.execute(
            "SELECT price FROM service JOIN device USING(stage) WHERE op=:op", action
        ).fetchone()[0]
        return base + self.adjust.get(action["op"], 0)

    def apply(self, db, action):
        self.executions += 1
        db.execute(
            """UPDATE device SET stage=(SELECT next FROM service
                       WHERE stage=device.stage AND op=:op)""",
            action,
        )


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.app = Repairs(self.db)

    def search(self, **kw):
        self.app.reads = self.app.quotes = self.app.executions = 0
        req = {"target": {"certified": True}, "action_costs": "app", "minimize": {}}
        r = inverse.preview(self.db, self.app, **(req | kw))
        self.assertEqual(self.db.execute("SELECT stage FROM device").fetchone()[0], 0)
        self.assertEqual(r["stats"]["output_reads"], self.app.reads)
        self.assertEqual(r["stats"].get("action_cost_calls", 0), self.app.quotes)
        self.assertEqual(r["stats"]["action_executions"], self.app.executions)
        return r

    def test_identical_states_keep_nondominated_routes_and_drop_cycles(self):
        for strategy in ("guided", "breadth"):
            short = self.search(max_steps=2, strategy=strategy)
            self.assertEqual(short["plans"][0]["cost"], 11)
            r = self.search(max_steps=100, strategy=strategy)
            self.assertTrue(r["exhaustive"])
            self.assertEqual(r["stats"]["states"], 4)
            self.assertEqual(r["stats"]["solutions"], 1)
            self.assertLess(r["stats"]["evaluations"], 20)
            self.assertEqual(r["frontier"], [{"steps": 2, "cost": 11}, {"steps": 3, "cost": 4}])
            (p,) = r["plans"]
            self.assertEqual(p["final_state"], short["plans"][0]["final_state"])
            self.assertEqual(p["cost"], 4)
            self.assertEqual(p["action_cost"], 4)
            self.assertEqual([s["action_cost"] for s in p["steps"]], [1, 1, 2])
            self.assertEqual([a["op"] for a in p["actions"]], ["book", "visit", "certify"])
        receipt = inverse.apply(self.db, self.app, json.loads(json.dumps(p)))
        self.assertEqual(receipt["status"], "applied")
        self.assertEqual((receipt["cost"], receipt["action_cost"]), (4, 4))
        self.assertEqual(self.app.reads, r["stats"]["output_reads"] + 4)
        self.assertEqual(self.app.quotes, r["stats"]["action_cost_calls"] + 3)

    def test_ceiling_only_prunes_irreversible_spending(self):
        req = {"minimize": {"in_use": {"per_unit": 100}}, "max_cost": 4}
        r = self.search(**req)
        self.assertTrue(r["exhaustive"])
        self.assertEqual(r["plans"][0]["steps"][0]["effects"]["in_use"]["after"], 7)
        self.assertGreater(r["stats"]["cost_pruned"], 0)
        self.assertEqual(self.search(**req, preserve=["in_use"])["status"], "unreachable")
        self.assertEqual(
            self.search(**req, always=[{"field": "in_use", "op": "<", "value": 7}])["status"],
            "unreachable",
        )
        self.assertEqual(self.search(max_cost=3)["status"], "unreachable")
        self.assertEqual(self.search(max_cost=3, max_evaluations=2)["status"], "unknown")
        r = self.search(max_cost=0, max_observations=1)
        self.assertEqual((r["status"], self.app.executions), ("unreachable", 0))

    def test_read_cap_reserves_shorter_alternative_to_same_state(self):
        for strategy in ("guided", "breadth"):
            for cap in range(1, 10):
                r = self.search(max_observations=cap, strategy=strategy)
                self.assertLessEqual(self.app.reads, cap)
                self.assertEqual(r["status"], "unknown" if cap < 7 else "found")
                if cap >= 7:
                    self.assertEqual(r["plans"][0]["cost"], 11 if cap == 7 else 4)
                    self.assertEqual(r["exhaustive"], cap >= 8)

    def test_transient_missing_quantity_may_recover_but_cannot_win(self):
        real = self.app.observe

        def observe(db):
            out = real(db)
            if out["in_use"]:
                del out["in_use"]
            return out

        self.app.observe = observe
        req = {"minimize": {"in_use": {"per_unit": 1}}, "max_cost": 4}
        self.assertEqual(self.search(**req)["plans"][0]["cost"], 4)
        r = self.search(**req, target={"certified": False}, max_steps=1)
        self.assertIn("Cannot price a final observation", r["obstacles"])
        self.assertEqual(r["stats"]["solutions"], 1)

    def test_price_drift_and_price_errors_after_prior_writes_roll_back(self):
        p = self.search()["plans"][0]
        original = list(self.db.iterdump())
        for adjustment in ({"visit": 1, "certify": -1}, {"certify": -1}, {"visit": 100}):
            self.app.adjust = adjustment
            with self.assertRaisesRegex(inverse.StalePlan, "different cost"):
                inverse.apply(self.db, self.app, p)
            self.assertEqual(original, list(self.db.iterdump()))
            self.assertFalse(self.db.in_transaction)
        self.app.adjust = {"visit": -3}
        with self.assertRaises(inverse.AdapterError):
            inverse.apply(self.db, self.app, p)
        self.assertEqual(original, list(self.db.iterdump()))
        self.db.execute("UPDATE service SET price=0 WHERE op='certify'")
        self.db.commit()
        with self.assertRaisesRegex(inverse.StalePlan, "database changed"):
            inverse.apply(self.db, self.app, p)

    def test_agent_can_choose_dynamic_quotes_and_rejects_stale_choice(self):
        host = inverse.Agent(self.db, self.app, allow_apply=True)
        schema = host.tools()[1]["parameters"]["properties"]["action_costs"]
        self.assertIn("app", [choice.get("const") for choice in schema["oneOf"]])
        result = host.call(
            "inverse_preview",
            {"target": {"certified": True}, "minimize": {}, "action_costs": "app", "max_cost": 4},
        )
        self.app.adjust = {"visit": 1}
        with self.assertRaises(inverse.StalePlan):
            host.call("inverse_apply", {"plan_id": result["plans"][0]["id"]})
        self.assertEqual(self.db.execute("SELECT stage FROM device").fetchone()[0], 0)

    def test_missing_quote_on_apply_is_stale(self):
        plan = self.search()["plans"][0]
        self.app.action_cost = None
        with self.assertRaises(inverse.StalePlan):
            inverse.apply(self.db, self.app, plan)
        self.assertEqual(self.db.execute("SELECT stage FROM device").fetchone()[0], 0)

    def test_fresh_replay_requotes_each_step(self):
        real = self.app.action_cost
        calls = []

        def stale(db, action):
            calls.append(action["op"])
            return real(db, action) + int(calls.count("book") > 1 and action["op"] == "book")

        self.app.action_cost = stale
        with self.assertRaisesRegex(inverse.AdapterError, "Inconsistent cost"):
            self.search()
        self.assertEqual(self.db.execute("SELECT stage FROM device").fetchone()[0], 0)

    def test_quote_is_opt_in_and_read_only(self):
        def broken(db, action):
            db.execute("UPDATE device SET stage=3")
            return 0

        self.app.action_cost = broken
        r = self.search(action_costs=None)
        self.assertEqual(r["plans"][0]["version"], 1)
        with self.assertRaises(sqlite3.DatabaseError):
            self.search()
        for bad in (-1, True, 1.1, None):
            self.app.action_cost = lambda db, a, x=bad: x
            with self.assertRaises(inverse.AdapterError):
                self.search()


class Mixer:
    """Five presets, one pair differing only in a hidden hardware revision."""

    @staticmethod
    def seed(db):
        db.executescript("""
            CREATE TABLE board(mode TEXT);
            INSERT INTO board VALUES ('off');
            CREATE TABLE presets(mode TEXT, gain INTEGER, band TEXT);
            INSERT INTO presets VALUES ('off',0,'dry'),('a',40,'dry'),('b',2,'dry'),
                                        ('c',2,'dry'),('d',3,'wet'),('e',5,'wet');
        """)

    @staticmethod
    def observe(db):
        gain, band = db.execute("SELECT gain,band FROM presets JOIN board USING(mode)").fetchone()
        return {"on": gain > 0, "gain": gain, "band": band}

    @staticmethod
    def actions(db):
        for (mode,) in db.execute("SELECT mode FROM presets WHERE mode!='off' ORDER BY mode DESC"):
            yield {"op": "load", "mode": mode}

    @staticmethod
    def apply(db, action):
        db.execute("UPDATE board SET mode=:mode", action)


class ChoiceTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        Mixer.seed(self.db)
        self.req = {
            "target": {"on": True},
            "minimize": {"gain": {"per_unit": 2}},
            "max_steps": 1,
            "limit": 10,
        }

    def preview(self, **kw):
        return inverse.preview(self.db, Mixer, **(self.req | kw))

    def test_grouping_and_ties_select_the_cheapest_per_choice(self):
        def modes(result):
            return [p["actions"][0]["mode"] for p in result["plans"]]

        self.assertEqual(modes(self.preview(minimize={"gain": 2}))[0], "a")
        self.assertEqual(modes(self.preview()), ["b", "c", "d", "e", "a"])
        self.assertEqual(modes(self.preview(distinct_by="view")), ["b", "d", "e", "a"])
        self.assertEqual(modes(self.preview(distinct_by="changes")), ["b", "d"])
        for strategy in ("guided", "breadth"):
            r = self.preview(distinct_by=["band"], limit=2, strategy=strategy)
            self.assertEqual(modes(r), ["b", "d"])
            self.assertEqual([p["choice"] for p in r["plans"]], [{"band": "dry"}, {"band": "wet"}])
            self.assertEqual(r["stats"]["replay_reads"], 4)
            self.assertEqual(r["stats"]["solutions"], 5)
            self.assertTrue(r["exhaustive"])

    def test_rules_add_and_cost_ceiling_is_inclusive(self):
        rules = [
            {"match": {}, "cost": 1},
            {"match": {"op": "load"}, "cost": 2},
            {"match": {"mode": "b"}, "cost": 7},
        ]
        r = self.preview(action_costs=rules, max_cost=7)
        (p,) = r["plans"]
        self.assertEqual((p["cost"], p["action_cost"], p["penalties"]), (7, 3, {"gain": 4}))
        self.assertEqual(p["actions"][0]["mode"], "c")
        rules[0]["cost"] = 90
        self.assertEqual(inverse.apply(self.db, Mixer, p)["status"], "applied")

    def test_date_and_decimal_rates_round_per_field(self):
        def observe(db):
            live = Mixer.observe(db)["on"]
            return {
                "on": live,
                "date": "2028-02-28" if live else "2028-03-01",
                "distance": 0.21 if live else 0.3,
            }

        app = Mixer()
        app.observe = observe
        r = inverse.preview(
            self.db,
            app,
            target={"on": True},
            minimize={"date": {"per_unit": 4}, "distance": {"per_unit": 11}},
            max_steps=1,
        )
        self.assertEqual(r["plans"][0]["penalties"], {"date": 8, "distance": 1})

    def test_invalid_prices_and_choice_specs(self):
        for req in [
            {"action_costs": "app"},
            {"action_costs": []},
            {"action_costs": [{"match": None, "cost": 0}]},
            {"action_costs": [{"match": {}, "cost": True}]},
            {"max_cost": False},
            {"max_cost": -1},
            {"minimize": {"gain": {"per_unit": 0}}},
            {"minimize": {"band": {"per_unit": 1}}},
            {"minimize": {"on": {"per_unit": 3}}},
            {"minimize": {"gain": {"per_unit": 1, "bad": 1}}},
            {"distinct_by": []},
            {"distinct_by": ["missing"]},
            {"distinct_by": "any"},
        ]:
            with self.subTest(req=req), self.assertRaises(ValueError):
                self.preview(**req)

    def test_host_uses_selected_plan_with_frozen_costs(self):
        host = inverse.Agent(self.db, Mixer, allow_apply=True, limit=10)
        props = host.tools()[1]["parameters"]["properties"]
        self.assertTrue({"action_costs", "max_cost", "distinct_by"}.issubset(props))
        self.assertEqual(props["action_costs"]["type"], "array")
        r = host.call(
            "inverse_preview",
            self.req
            | {"max_cost": 7, "distinct_by": ["band"], "action_costs": [{"match": {}, "cost": 1}]},
        )
        p = r["plans"][1]
        p["cost"] = 0
        self.assertEqual(host.call("inverse_apply", {"plan_id": p["id"]})["status"], "applied")
        self.assertEqual(Mixer.observe(self.db)["band"], "wet")

    def test_existing_checkout_decision_flips_and_schedule_groups(self):
        for app in (shop, schedule):
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            app.seed(db)
            if app is shop:
                request = {
                    "target": {"total_cents": 5500},
                    "preserve": ["units.lamp", "units.cable", "service", "days_to_arrival"],
                    "minimize": {"units.clips": 3, "units.fuse": 1},
                    "max_steps": 2,
                }
                legacy = inverse.preview(db, app, **request)
                self.assertEqual(legacy["plans"][0]["actions"][0]["sku"], "fuse")
                r = inverse.preview(
                    db, app, **request, action_costs=[{"match": {"op": "add"}, "cost": 3}]
                )
                self.assertEqual([p["cost"] for p in r["plans"]], [6, 7])
                inverse.apply(db, app, r["plans"][0])
                self.assertEqual(app.observe(db)["units.clips"], 1)
                self.assertEqual(app.observe(db)["total_cents"], 5500)
            else:
                request = {
                    "target": {"project_end": "2027-02-19"},
                    "preserve": ["estimates", "team", "leave", "other_commitments"],
                    "max_steps": 2,
                    "limit": 4,
                }
                r = inverse.preview(db, app, **request, distinct_by=["owner.ingest"])
                self.assertEqual((r["stats"]["solutions"], len(r["plans"])), (4, 2))
