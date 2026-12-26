import itertools
import json
import random
import sqlite3
import tempfile
import unittest
from pathlib import Path

import inverse


class Switches:
    """All state is in a private table. Individual effects can be completely invisible."""

    def __init__(self, db, n, terms):
        self.terms = terms
        self.calls = self.reads = 0
        db.execute("CREATE TABLE flags(id INTEGER PRIMARY KEY, active INTEGER DEFAULT 0)")
        db.executemany("INSERT INTO flags(id) VALUES (?)", [(i,) for i in range(n)])
        db.commit()

    def actions(self, db):
        return [{"id": i} for (i,) in db.execute("SELECT id FROM flags WHERE NOT active")]

    def observe(self, db):
        self.reads += 1
        on = {i for (i,) in db.execute("SELECT id FROM flags WHERE active")}
        return {"score": sum(w for group, w in self.terms.items() if on.issuperset(group))}

    def apply(self, db, action):
        self.calls += 1
        db.execute("UPDATE flags SET active=1 WHERE id=:id", action)


class Workflow:
    """An invisible prerequisite enables a second operation."""

    fail = None

    def seed(self, db):
        db.executescript("""
            CREATE TABLE job(stage INTEGER, result TEXT, protected INTEGER);
            INSERT INTO job VALUES (0, 'pending', 9);
            CREATE TABLE history(id INTEGER PRIMARY KEY AUTOINCREMENT, stage INTEGER);
            CREATE TRIGGER log AFTER UPDATE ON job BEGIN
                INSERT INTO history(stage) VALUES (NEW.stage);
            END;
            CREATE TABLE hidden(k TEXT, b BLOB, PRIMARY KEY(k,b)) WITHOUT ROWID;
            INSERT INTO hidden VALUES ('foo',X'00');
        """)

    def observe(self, db):
        result, x = db.execute("SELECT result,protected FROM job").fetchone()
        return {"result": result, "protected": x}

    def actions(self, db):
        (stage,) = db.execute("SELECT stage FROM job").fetchone()
        if stage == 0:
            return [{"op": "unlock"}, {"op": "denied"}]
        if stage == 1 and self.fail != "permission":
            return [{"op": "run"}]
        return []

    def apply(self, db, action):
        if action["op"] == "denied":
            db.execute("UPDATE job SET protected=0")
            raise inverse.Rejected("disabled")
        if action["op"] == "unlock":
            db.execute("UPDATE job SET stage=1")
            return
        db.execute("UPDATE job SET result='done',stage=2")
        if self.fail == "reject":
            raise inverse.Rejected("insufficient resources")
        if self.fail == "crash":
            raise RuntimeError("second write failed")
        if self.fail == "hidden":
            db.execute("DELETE FROM hidden")
        if self.fail == "commit":
            db.commit()
        if self.fail == "schema":
            db.execute("DROP TABLE hidden")
        if self.fail == "observe":
            db.execute("UPDATE job SET protected=1")


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def test_canceling_pairs_neutral_actions_and_exact_counts(self):
        app = Switches(self.db, 4, {(0, 1): 1, (2, 3): -1})
        request = {"target": {"score": 1}, "max_steps": 4}
        small = inverse.preview(self.db, app, **request, max_evaluations=4)
        self.assertEqual((small["status"], small["exhaustive"]), ("unknown", False))
        self.assertEqual(small["stats"]["states"], 5)
        app.calls = app.reads = 0
        result = inverse.preview(self.db, app, **request)
        self.assertTrue(result["exhaustive"])
        self.assertEqual(result["stats"]["states"], 16)
        self.assertEqual(result["stats"]["solutions"], 3)
        self.assertEqual(result["stats"]["action_executions"], app.calls)
        self.assertEqual(result["stats"]["output_reads"], app.reads)
        best = result["plans"][0]
        self.assertEqual(best["steps"][0]["effects"], {})
        self.assertEqual({x["id"] for x in best["actions"]}, {0, 1})
        self.assertEqual(app.observe(self.db)["score"], 0)
        inverse.apply(self.db, app, json.loads(json.dumps(best)))
        self.assertEqual(app.observe(self.db)["score"], 1)

    def test_third_order_no_single_or_pair_signal(self):
        app = Switches(self.db, 4, {(1, 2, 3): 1})
        out = inverse.preview(self.db, app, target={"score": 1}, max_steps=2)
        self.assertEqual(out["status"], "unreachable")
        self.assertTrue(out["exhaustive"])
        self.assertEqual(out["stats"]["evaluations"], 16)
        longer = inverse.preview(self.db, app, target={"score": 1}, max_steps=3)
        self.assertTrue(longer["exhaustive"])
        self.assertEqual(len(longer["plans"][0]["actions"]), 3)

    def test_oracle_all_subsets_signed_and_higher_order(self):
        # Enumerate in a different representation without the planner or app.
        app = Switches(self.db, 5, {})
        rng = random.Random(84)
        subsets = [s for n in range(4) for s in itertools.combinations(range(5), n)]
        for _ in range(12):
            app.terms = {s: rng.randrange(-2, 3) for s in rng.sample(subsets[1:], 8)}
            goal = rng.randrange(-2, 3)
            expected = {
                s
                for s in subsets
                if sum(v for key, v in app.terms.items() if all(k in s for k in key)) == goal
            }
            for strategy in ("guided", "breadth"):
                result = inverse.preview(
                    self.db, app, target={"score": goal}, max_steps=3, strategy=strategy, limit=30
                )
                actual = {tuple(sorted(a["id"] for a in p["actions"])) for p in result["plans"]}
                self.assertTrue(result["exhaustive"])
                self.assertEqual(expected, actual)

    def test_exact_budget_and_noop(self):
        app = Switches(self.db, 1, {(0,): 2})
        for budget, status, done in [(0, "unknown", False), (1, "unreachable", True)]:
            r = inverse.preview(self.db, app, target={"score": 3}, max_evaluations=budget)
            self.assertEqual((r["status"], r["exhaustive"]), (status, done))
        r = inverse.preview(self.db, app, target={"score": 0}, max_steps=0, max_evaluations=0)
        self.assertTrue(r["exhaustive"])
        self.assertEqual(r["plans"][0]["actions"], [])
        inverse.apply(self.db, app, r["plans"][0])

    def test_found_does_not_imply_exhaustive(self):
        app = Switches(self.db, 4, {(0,): 1, (3,): 1})
        result = inverse.preview(self.db, app, target={"score": 1}, max_evaluations=1)
        self.assertEqual(result["status"], "found")
        self.assertFalse(result["exhaustive"])
        self.assertEqual(len(result["plans"]), 1)
        self.assertEqual(result["stop"], "budget")

    def test_neither_order_nor_permissions_assumed(self):
        app = Workflow()
        app.seed(self.db)
        r = inverse.preview(self.db, app, target={"result": "done"}, preserve=["protected"])
        self.assertEqual(r["stats"]["rejected"], 1)
        self.assertEqual(r["obstacles"], {"disabled": 1})
        (plan,) = r["plans"]
        self.assertEqual(plan["actions"], [{"op": "unlock"}, {"op": "run"}])
        self.assertEqual(plan["tables"]["history"]["inserted"], 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM history").fetchone()[0], 0)
        inverse.apply(self.db, app, plan)
        self.assertEqual(self.db.execute("SELECT stage FROM history").fetchall(), [(1,), (2,)])
        with self.assertRaises(inverse.StalePlan):
            inverse.apply(self.db, app, plan)

    def test_rollback_after_both_writes_even_on_hidden_or_schema_divergence(self):
        app = Workflow()
        app.seed(self.db)
        plan = inverse.preview(self.db, app, target={"result": "done"}, preserve=["protected"])[
            "plans"
        ][0]
        original = list(self.db.iterdump())
        for failure, error in (
            ("reject", inverse.StalePlan),
            ("permission", inverse.StalePlan),
            ("hidden", inverse.StalePlan),
            ("observe", inverse.StalePlan),
            ("crash", RuntimeError),
            ("commit", sqlite3.DatabaseError),
            ("schema", sqlite3.DatabaseError),
        ):
            with self.subTest(failure=failure):
                app.fail = failure
                with self.assertRaises(error):
                    inverse.apply(self.db, app, plan)
                self.assertFalse(self.db.in_transaction)
                self.assertEqual(list(self.db.iterdump()), original)

    def test_wal_other_connection_hidden_edit_and_writer_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "user data.sqlite"
            db = sqlite3.connect(path, timeout=0)
            writer = sqlite3.connect(path, timeout=0)
            try:
                db.execute("PRAGMA journal_mode=wal")
                app = Workflow()
                app.seed(db)
                p = inverse.preview(db, app, target={"result": "done"})["plans"][0]
                writer.execute("UPDATE hidden SET b=X'01'")
                with self.assertRaises(sqlite3.OperationalError):
                    inverse.apply(db, app, p)
                writer.commit()
                with self.assertRaises(inverse.StalePlan):
                    inverse.apply(db, app, p)
                self.assertEqual(app.observe(db)["result"], "pending")
                new = inverse.preview(db, app, target={"result": "done"})["plans"][0]
                inverse.apply(db, app, new)
                self.assertEqual(app.observe(writer)["result"], "done")
            finally:
                db.close()
                writer.close()

    def test_no_use_of_callers_open_transaction(self):
        app = Workflow()
        app.seed(self.db)
        plan = inverse.preview(self.db, app, target={"result": "done"})["plans"][0]
        self.db.execute("DELETE FROM hidden")
        with self.assertRaises(ValueError):
            inverse.preview(self.db, app, target={"result": "done"})
        with self.assertRaises(ValueError):
            inverse.apply(self.db, app, plan)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.db.execute("SELECT count(*) FROM hidden").fetchone()[0], 0)

    def test_edited_plan_and_ill_formed_requests(self):
        app = Workflow()
        app.seed(self.db)
        plan = inverse.preview(self.db, app, target={"result": "done"})["plans"][0]
        plan["actions"][1] = {"op": "unlock"}
        with self.assertRaises(inverse.InvalidPlan):
            inverse.apply(self.db, app, plan)
        for extra in [
            {"target": {}},
            {"preserve": "result"},
            {"preserve": ["missing"]},
            {"target": {"missing": 4}},
            {"limit": 0},
            {"max_evaluations": True},
            {"minimize": {"result": -9}},
            {"max_steps": -1},
            {"target": {"result": float("nan")}},
        ]:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                inverse.preview(self.db, app, **({"target": {"result": "done"}} | extra))

    def test_known_business_refusals_only(self):
        app = Workflow()
        app.seed(self.db)
        app.fail = "crash"
        with self.assertRaisesRegex(RuntimeError, "second write"):
            inverse.preview(self.db, app, target={"result": "done"})
        self.assertEqual(app.observe(self.db)["result"], "pending")

    def test_row_factory_quoted_table_and_null_vs_missing(self):
        class Keyed:
            def observe(self, db):
                row = db.execute('SELECT * FROM "a b"').fetchone()
                return {"done": bool(row["yes"])} | ({} if row["yes"] else {"optional": None})

            def actions(self, db):
                return [{"finish": True}]

            def apply(self, db, action):
                db.execute('UPDATE "a b" SET yes=1')

        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            'CREATE TABLE "a b"(rowid TEXT, yes INTEGER); INSERT INTO "a b" VALUES ("a",0);'
        )
        app = Keyed()
        desired = {"target": {"done": True}, "max_steps": 1}
        p = inverse.preview(self.db, app, **desired)["plans"][0]
        self.assertEqual(p["effects"]["optional"], {"before": None})
        fixed = inverse.preview(self.db, app, **desired, preserve=["optional"])
        self.assertEqual(fixed["status"], "unreachable")
        self.assertEqual(inverse.preview(self.db, app, target={"done": 1})["status"], "unreachable")
        inverse.apply(self.db, app, p)
        self.assertEqual(app.observe(self.db), {"done": True})

    def test_unsafe_journal_and_untrusted_reads(self):
        app = Workflow()
        app.seed(self.db)
        self.db.execute("PRAGMA journal_mode=OFF")
        plan = inverse.preview(self.db, app, target={"result": "done"})["plans"][0]
        with self.assertRaisesRegex(inverse.AdapterError, "journaling"):
            inverse.apply(self.db, app, plan)
        self.assertEqual(app.observe(self.db)["result"], "pending")

        def leaked_write(db):
            db.execute("DELETE FROM job")
            return {"a": 0}

        app.observe = leaked_write
        with self.assertRaises(sqlite3.DatabaseError):
            inverse.preview(self.db, app, target={"a": 1})
        self.assertEqual(self.db.execute("SELECT count(*) FROM job").fetchone()[0], 1)

    def test_changed_view_detected_before_execute(self):
        app = Workflow()
        app.seed(self.db)
        plan = inverse.preview(self.db, app, target={"result": "done"})["plans"][0]
        app.observe = lambda db: {"result": "revised"}
        app.apply = lambda *args: self.fail("should not be called")
        with self.assertRaises(inverse.StalePlan):
            inverse.apply(self.db, app, plan)
