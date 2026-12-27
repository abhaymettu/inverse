import sqlite3
import unittest

import inverse


class Line:
    def __init__(self):
        self.finished = []
        self.staged = True
        self.drift = False

    def observe(self, db):
        (n,) = db.execute("SELECT n FROM line").fetchone()
        first = {"safe": n != 3, "pieces": n}

        def finish():
            self.finished.append(n)
            return {"capacity": 4, "total": n * 10 + int(self.drift and n == 2)}

        return inverse.staged(first, finish) if self.staged else first | finish()

    def actions(self, db):
        (n,) = db.execute("SELECT n FROM line").fetchone()
        for value in {0: (1, 3), 1: (3, 4, 2)}.get(n, ()):
            yield {"set": value}

    def apply(self, db, action):
        db.execute("UPDATE line SET n=?", (action["set"],))


class StagedTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("CREATE TABLE line(n INTEGER); INSERT INTO line VALUES (0);")
        self.app = Line()

    def search(self, **kwargs):
        self.app.finished.clear()
        return inverse.preview(
            self.db,
            self.app,
            target={"total": 20},
            always=[
                {"field": "pieces", "op": "<", "value": 4},
                {"field": "pieces", "op": "<=", "other": "capacity"},
                {"terms": {"pieces": 10, "total": -1}, "op": "<=", "value": 1},
            ],
            preserve=["safe"],
            minimize={"pieces": 2},
            **kwargs,
        )

    def test_preserve_prices_budgets_and_forward_replays(self):
        for strategy in ("guided", "breadth"):
            for limits in ({}, {"max_observations": 6}, {"max_work": 12}, {"max_evaluations": 4}):
                with self.subTest(strategy=strategy, limits=limits):
                    self.app.staged = False
                    eager = self.search(strategy=strategy, **limits)
                    self.app.staged = True
                    report = self.search(strategy=strategy, **limits)
                    skipped = report["stats"].pop("staged_skips", 0)
                    self.assertEqual(report, eager)
                    self.assertEqual(
                        len(self.app.finished) + skipped, report["stats"]["output_reads"]
                    )
                    if not limits:
                        self.assertEqual(skipped, 1 if strategy == "guided" else 2)
                        self.assertEqual(self.app.finished[-3:], [0, 1, 2])
                        self.assertNotIn(4, self.app.finished)
                        self.assertEqual(3 in self.app.finished, strategy == "guided")

    def test_report_only_observed_obstacles(self):
        report = inverse.preview(
            self.db,
            self.app,
            target={"total": 20},
            preserve=["safe"],
            always=[{"field": "total", "op": "<", "value": 30}],
            strategy="breadth",
        )
        # State 3 is reached twice and already fails on safety. Only state 4
        # runs the second stage and reveals a failure of the total limit.
        self.assertEqual(report["obstacles"], {"Would change safe": 2, "always[0] failed": 1})
        self.assertNotIn(3, self.app.finished)

    def test_apply_recomputes_both_stages_and_rolls_back_on_drift(self):
        plan = self.search()["plans"][0]
        self.app.drift = True
        self.app.finished.clear()
        with self.assertRaises(inverse.StalePlan):
            inverse.apply(self.db, self.app, plan)
        self.assertEqual(self.app.finished, [0, 1, 2])
        self.assertEqual(self.db.execute("SELECT n FROM line").fetchone(), (0,))
        self.app.drift = False
        inverse.apply(self.db, self.app, plan)
        self.assertEqual(self.db.execute("SELECT n FROM line").fetchone(), (2,))

    def test_validate_both_parts_and_reject_writes(self):
        for first, finish in (([], dict), ({}, list), ({"x": 1}, lambda: {"x": 2}), ({}, 1)):
            self.app.observe = lambda db, a=first, b=finish: inverse.staged(a, b)
            with self.assertRaises(inverse.AdapterError):
                self.search()
        self.app.observe = lambda db: inverse.staged({}, lambda: db.execute("DELETE FROM line"))
        with self.assertRaises(sqlite3.DatabaseError):
            self.search()
        self.assertEqual(self.db.execute("SELECT n FROM line").fetchone(), (0,))
