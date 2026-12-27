"""Check minimum turn counts against direct search and replay on a fresh game."""

import sqlite3
from contextlib import closing
from time import perf_counter

import doorkey
import ordinary
from demo import request

import inverse


def check(name, limit):
    params = request(name) | {"max_evaluations": limit}
    start = perf_counter()
    direct = ordinary.solve(name, 1, params["max_steps"])
    elapsed = perf_counter() - start
    best = {str(p["key"]): p["cost"] for p in direct["choices"]}
    with closing(sqlite3.connect(":memory:")) as db:
        doorkey.seed(db)
        start = perf_counter()
        report = inverse.preview(db, doorkey, **params)
        seconds = perf_counter() - start
    choices = {}
    for plan in report["plans"]:
        buttons = [a["button"] for a in plan["actions"]]
        key, _ = ordinary.replay(name, 1, buttons)
        assert key == plan["choice"]["key"] and len(buttons) == plan["cost"]
        choices[str(key)] = plan["cost"]
    assert all(best[k] <= price for k, price in choices.items())
    if limit == 10000:
        assert report["exhaustive"] and choices == best
    print(
        f"{name} at {limit}: {len(choices)}/{len(best)} choices, {report['stop']}. "
        f"Inverse {seconds:.3f}s, direct {elapsed:.3f}s"
    )


if __name__ == "__main__":
    check("finish", 10000)
    check("stash", 10000)
    check("finish", 1000)
