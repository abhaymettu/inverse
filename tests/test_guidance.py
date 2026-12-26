import sqlite3
import unittest

import inverse


class Gates:
    """Unrelated operations plus a trigger whose prerequisite isn't in the view."""

    def __init__(self, db):
        db.executescript("""
            CREATE TABLE outbox(ready INTEGER, sent INTEGER);
            INSERT INTO outbox VALUES (0, 0);
            CREATE TABLE distractions(id INTEGER PRIMARY KEY, val INTEGER DEFAULT 0);
            CREATE TABLE requests(id INTEGER PRIMARY KEY);
            CREATE TRIGGER send AFTER INSERT ON requests BEGIN
                UPDATE outbox SET sent=ready;
            END;
        """)
        db.executemany("INSERT INTO distractions(id) VALUES (?)", [(i,) for i in range(30)])
        db.commit()

    def actions(self, db):
        for (i,) in db.execute("SELECT id FROM distractions WHERE val=0"):
            yield {"op": "adjust", "id": i}
        yield {"op": "write"}
        yield {"op": "submit"}

    def observe(self, db):
        return {"delivered": bool(db.execute("SELECT sent FROM outbox").fetchone()[0])}

    def apply(self, db, action):
        if action["op"] == "write":
            db.execute("UPDATE outbox SET ready=1")
        elif action["op"] == "submit":
            db.execute("INSERT INTO requests DEFAULT VALUES")
        else:
            db.execute("UPDATE distractions SET val=1 WHERE id=:id", action)


class GuidanceTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def test_trigger_read_after_write_both_neutral(self):
        app = Gates(self.db)
        req = {"target": {"delivered": True}, "max_steps": 2, "max_evaluations": 33}
        direct = inverse.preview(self.db, app, **req, strategy="breadth")
        guided = inverse.preview(self.db, app, **req)
        self.assertEqual(direct["status"], "unknown")
        self.assertFalse(guided["exhaustive"])
        self.assertEqual(guided["plans"][0]["actions"], [{"op": "write"}, {"op": "submit"}])
        self.assertEqual(guided["stats"]["evaluations"], 33)
        self.assertEqual(guided["stats"]["replay_executions"], 2)

    def test_preserve_every_step_even_if_restored(self):
        class App:
            def observe(self, db):
                (n,) = db.execute("SELECT n FROM t").fetchone()
                return {"n": n, "safe": n != 1}

            def actions(self, db):
                return [{"op": "increment"}]

            def apply(self, db, action):
                db.execute("UPDATE t SET n=n+1")

        self.db.executescript("CREATE TABLE t(n); INSERT INTO t VALUES(0);")
        fixed = {"target": {"n": 2}, "max_steps": 2}
        self.assertEqual(inverse.preview(self.db, App(), **fixed)["status"], "found")
        result = inverse.preview(self.db, App(), **fixed, preserve=["safe"])
        self.assertEqual(result["status"], "unreachable")
        self.assertEqual(result["obstacles"], {"Would change safe": 1})

    def test_plan_can_get_worse_before_it_gets_better(self):
        class App:
            def actions(self, db):
                return [{"delta": -7}, {"delta": 9}]

            def observe(self, db):
                return {"n": db.execute("SELECT n FROM t").fetchone()[0]}

            def apply(self, db, action):
                db.execute("UPDATE t SET n=n+:delta", action)

        self.db.executescript("CREATE TABLE t(n); INSERT INTO t VALUES(0);")
        report = inverse.preview(self.db, App(), target={"n": 2}, max_steps=2, max_evaluations=3)
        self.assertEqual(report["status"], "found")
        self.assertFalse(report["exhaustive"])
        inverse.apply(self.db, App(), report["plans"][0])
        self.assertEqual(App().observe(self.db), {"n": 2})
