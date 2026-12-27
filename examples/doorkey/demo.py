"""Two independent requests on copies of one game. Run with python demo.py."""

import sqlite3
from contextlib import closing

import doorkey

import inverse


def request(name):
    common = {
        "minimize": {"turns": {"per_unit": 1}},
        "distinct_by": ["key"],
        "max_evaluations": 10000,
        "limit": 10,
    }
    if name == "finish":
        return dict(
            common,
            target={"won": True},
            max_steps=10,
            where=[{"field": "reward", "op": ">=", "value": 0.96}],
        )
    if name == "stash":
        return dict(
            common, target={"open": True, "carrying": False}, preserve=["position"], max_steps=5
        )
    raise ValueError(name)


if __name__ == "__main__":
    for name in ("finish", "stash"):
        with closing(sqlite3.connect(":memory:")) as db:
            doorkey.seed(db)
            result = inverse.preview(db, doorkey, **request(name))
            print(name, result["stop"], "from", result["baseline"])
            for plan in result["plans"]:
                print(
                    plan["cost"],
                    "turns",
                    plan["choice"],
                    " ".join(a["button"] for a in plan["actions"]),
                )
            if result["plans"]:
                inverse.apply(db, doorkey, result["plans"][0])
                print("Applied first choice", doorkey.observe(db))
