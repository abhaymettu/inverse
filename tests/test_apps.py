import itertools
import json
import sqlite3
import unittest
from datetime import date, timedelta

import inverse
from inverse.examples import schedule, shop


def schedule_request(db):
    before = schedule.observe(db)
    end = date.fromisoformat(before["project_end"]) - timedelta(weeks=2)
    return {
        "target": {"project_end": str(end)},
        "preserve": ["team", "estimates", "leave", "other_commitments"],
        "minimize": {k: 5 if k == "owner.ingest" else 1 for k in before if k.startswith("owner.")},
        "max_steps": 2,
        "limit": 8,
    }


def shop_request():
    return {
        "target": {"total_cents": 5500},
        "preserve": ["units.lamp", "units.cable", "service", "days_to_arrival"],
        "minimize": {"units.clips": 3, "units.fuse": 1, "units.bulb": 2},
        "max_steps": 2,
    }


class AppTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def test_schedule_and_independent_direct_enumeration(self):
        schedule.seed(self.db)
        request = schedule_request(self.db)
        before = schedule.observe(self.db)
        original = list(self.db.iterdump())
        result = inverse.preview(self.db, schedule, **request)
        self.assertEqual(original, list(self.db.iterdump()))
        self.assertEqual(result["baseline"]["project_end"], "2027-03-05")
        self.assertEqual(request["target"]["project_end"], "2027-02-19")
        self.assertTrue(result["exhaustive"])
        self.assertGreater(result["stats"]["preservation_failures"], 0)
        self.assertEqual([p["cost"] for p in result["plans"]], [2, 6, 6, 6])
        # With bookings fixed, only assignments survive. Enumerate unordered
        # assignments to distinct tasks, without consulting the planner's paths.
        options = [a for a in schedule.actions(self.db) if a["op"] == "assign"]
        expected = set()
        for n in (1, 2):
            for choice in itertools.combinations(options, n):
                if len({a["task"] for a in choice}) < n:
                    continue
                for a in choice:
                    schedule.apply(self.db, a)
                if schedule.observe(self.db)["project_end"] == "2027-02-19":
                    expected.add(frozenset((a["task"], a["to"]) for a in choice))
                self.db.rollback()
        actual = {frozenset((a["task"], a["to"]) for a in p["actions"]) for p in result["plans"]}
        self.assertEqual(actual, expected)
        inverse.apply(self.db, schedule, result["plans"][0])
        after = schedule.observe(self.db)
        self.assertEqual(after["project_end"], "2027-02-19")
        for key in request["preserve"]:
            self.assertEqual(before[key], after[key])

    def test_shop_threshold_trigger_and_weighted_alternatives(self):
        shop.seed(self.db)
        result = inverse.preview(self.db, shop, **shop_request())
        self.assertTrue(result["exhaustive"])
        self.assertEqual(result["baseline"]["total_cents"], 5960)
        first, other = result["plans"]
        self.assertEqual(first["cost"], 1)
        self.assertEqual(other["cost"], 3)
        self.assertEqual(len(first["actions"]), 2)
        self.assertEqual(first["steps"][0]["effects"]["total_cents"]["after"], 6180)
        self.assertEqual(first["tables"]["ledger"]["inserted"], 2)
        self.assertEqual(first["tables"]["products"]["updated"], 1)
        self.assertEqual(first["effects"]["shipping_cents"], {"before": 900, "after": 0})
        inverse.apply(self.db, shop, first)
        view = shop.observe(self.db)
        self.assertEqual(view["total_cents"], 5500)
        self.assertEqual(view["units.fuse"], 2)
        self.assertEqual(view["available"]["fuse"], 3)
        with self.assertRaises(inverse.StalePlan):
            inverse.apply(self.db, shop, other)

    def test_partial_search_can_replay_all_example_alternatives(self):
        for app, request, cap, costs, replay in (
            (schedule, schedule_request, 75, [2, 6, 6, 6], 12),
            (shop, lambda db: shop_request(), 20, [1, 3], 5),
        ):
            with self.subTest(app=app):
                db = sqlite3.connect(":memory:")
                self.addCleanup(db.close)
                app.seed(db)
                options = request(db)
                limited = inverse.preview(db, app, **options, max_observations=cap)
                self.assertFalse(limited["exhaustive"])
                self.assertEqual(limited["stop"], "observations")
                self.assertEqual(limited["stats"]["replay_reads"], replay)
                self.assertEqual(limited["stats"]["output_reads"], cap)
                self.assertEqual([p["cost"] for p in limited["plans"]], costs)
                full = inverse.preview(db, app, **options)
                self.assertTrue(full["exhaustive"])
                self.assertEqual(limited["plans"], full["plans"])

    def test_tools_are_bound_and_choice_is_explicit(self):
        shop.seed(self.db)
        host = inverse.Agent(self.db, shop, allow_apply=True, max_steps=2)
        self.assertEqual(len(json.loads(json.dumps(host.tools()))), 3)
        baseline = host.call("inverse_observe", {})
        with self.assertRaises(ValueError):
            host.call("inverse_preview", shop_request() | {"max_steps": 3})
        with self.assertRaises(ValueError):
            host.call("inverse_preview", shop_request() | {"app": "other"})
        plans = host.call("inverse_preview", shop_request())["plans"]
        self.assertEqual(baseline, shop.observe(self.db))
        with self.assertRaises(inverse.InvalidPlan):
            host.call("inverse_apply", {"plan_id": "0"})
        with self.assertRaises(inverse.InvalidPlan):
            host.call("inverse_apply", {"plan_id": plans[0]["id"], "actions": []})
        read_only = inverse.Agent(self.db, shop)
        self.assertEqual(len(read_only.tools()), 2)
        with self.assertRaises(ValueError):
            read_only.call("inverse_apply", {"plan_id": plans[0]["id"]})
        # A caller cannot modify pending plans via references in the result.
        plans[1]["actions"].clear()
        chosen = {"plan_id": plans[1]["id"]}
        host.call("inverse_apply", chosen)
        self.assertEqual(shop.observe(self.db)["units.clips"], 1)
        with self.assertRaises(inverse.InvalidPlan):
            host.call("inverse_apply", chosen)

    def test_repreview_replaces_choices(self):
        shop.seed(self.db)
        host = inverse.Agent(self.db, shop, allow_apply=True)
        plan = host.call("inverse_preview", shop_request())["plans"][0]
        host.call("inverse_preview", {"target": {"total_cents": 1}, "max_steps": 0})
        with self.assertRaises(inverse.InvalidPlan):
            host.call("inverse_apply", {"plan_id": plan["id"]})
