"""Local one-request CLI for the example apps and host-supplied adapters."""

import json
import sqlite3
import sys
from argparse import ArgumentParser
from contextlib import closing
from pathlib import Path

from . import AdapterError, Agent, InvalidPlan, apply, preview
from .examples import schedule, shop


def _input():
    data = json.load(sys.stdin)
    if type(data) is not dict:
        raise ValueError("Supply a JSON object on standard input")
    return data


def _run(args, app):
    if args.command == "init":
        # Exclusive creation is critical. Never seed an existing database.
        args.database.touch(exist_ok=False)
    uri = args.database.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        if args.command == "init":
            db.execute("PRAGMA foreign_keys = ON")
            app.seed(db)
            db.commit()
        if args.command in ("observe", "init"):
            return Agent(db, app).call("inverse_observe", {})
        payload = _input()
        if args.command == "preview":
            return preview(db, app, **payload)
        selected = [p for p in payload.get("plans", []) if p["id"] == args.choose]
        if len(selected) != 1:
            raise InvalidPlan("Choose the exact ID of one plan in this preview")
        return apply(db, app, selected[0])


def main(apps=None):
    """Pass a mapping to pin the adapters available to a custom entry point."""
    if apps is None:
        apps = {"schedule": schedule, "shop": shop}
    parser = ArgumentParser(prog="inverse", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (
        ("init", "create a new disposable example database and print its view"),
        ("observe", "read the current observations"),
        ("preview", "read a request object from stdin and print checked alternatives"),
        ("apply", "read trusted preview JSON from stdin and commit the selected plan"),
    ):
        choices = sorted(k for k, v in apps.items() if command != "init" or hasattr(v, "seed"))
        if command == "init" and not choices:
            continue
        sub = commands.add_parser(command, help=help_text)
        sub.add_argument("app", choices=choices)
        sub.add_argument("database", type=Path)
        if command == "apply":
            sub.add_argument("--choose", required=True, metavar="PLAN_ID")
    args = parser.parse_args()
    try:
        result = _run(args, apps[args.app])
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        sqlite3.Error,
        AdapterError,
    ) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0
