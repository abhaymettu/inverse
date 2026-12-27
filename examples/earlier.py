"""Print verified alternatives. This example never commits a plan."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import inverse
from inverse.examples import schedule


def main():
    request = json.loads(Path(__file__).with_name("schedule.json").read_text())
    with closing(sqlite3.connect(":memory:")) as db:
        schedule.seed(db)
        result = inverse.preview(db, schedule, **request)
        for plan in result["plans"]:
            moves = ", ".join(f"{a['task']} → {a['to']}" for a in plan["actions"])
            print(f"{plan['cost']}  {moves}")
        if result["plans"]:
            print("Verified finish", result["plans"][0]["effects"]["project_end"]["after"])
        else:
            print(result["status"], result["stop"])
        print("Stored finish  ", schedule.observe(db)["project_end"])


if __name__ == "__main__":
    main()
