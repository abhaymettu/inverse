"""Fast checks on disposable copies. Run with python -m unittest."""

import sqlite3
import unittest

import doorkey
from demo import request

import inverse


class EpisodeTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        doorkey.seed(self.db)

    def test_stale(self):
        before = doorkey.observe(self.db)
        result = inverse.preview(self.db, doorkey, **request("stash"))
        self.assertEqual(doorkey.observe(self.db), before)
        self.assertTrue(result["exhaustive"])
        self.assertEqual([5, 5], [p["cost"] for p in result["plans"]])
        with self.db:
            doorkey.apply(self.db, {"button": "left"})
        changed = doorkey.observe(self.db)
        with self.assertRaises(inverse.StalePlan):
            inverse.apply(self.db, doorkey, result["plans"][0])
        self.assertEqual(doorkey.observe(self.db), changed)

    def test_toggle_without_key(self):
        with self.db:
            for button in ("left", "toggle"):
                doorkey.apply(self.db, {"button": button})
        state = doorkey.observe(self.db)
        self.assertTrue(state["locked"])
        self.assertEqual(state["turns"], 2)
