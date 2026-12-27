"""Replan a disposable workshop order in a local Django Oscar database."""

import argparse
import json
import sqlite3
import sys
import time
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path

import app
from request import request


def connect(path):
    path = Path(path).resolve(strict=True)
    db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
    if db.execute("PRAGMA application_id").fetchone()[0] != app.SAMPLE_ID:
        db.close()
        raise ValueError("Expected a sample created with init")
    db.execute("PRAGMA foreign_keys=ON")
    return db


def pounds(text):
    try:
        value = Decimal(text) * 100
        if value.is_finite() and 0 <= value <= 10**10 and value == int(value):
            return int(value)
    except (InvalidOperation, OverflowError):
        pass
    raise argparse.ArgumentTypeError("Enter a non-negative GBP amount to the penny")


def arguments():
    cli = argparse.ArgumentParser(description=__doc__)
    cmds = cli.add_subparsers(dest="cmd", required=True)
    for name, desc in [
        ("init", "Create a fresh store from migrations and seed data"),
        ("show", "Reprice the stored basket directly with Oscar"),
        ("manual", "Update quantities with Oscar's normal basket formset"),
        ("preview", "Find alternative baskets and save a new JSON report"),
        ("apply", "Commit one numbered option from a saved report"),
    ]:
        cmd = cmds.add_parser(name, help=desc)
        cmd.add_argument("db", type=Path)
        if name in ("preview", "apply"):
            cmd.add_argument("report", type=Path)
        if name == "preview":
            cmd.add_argument("--budget", type=pounds, required=True, help="GBP ceiling")
            cmd.add_argument(
                "--people", type=int, required=True, help="Minimum supplies at each step"
            )
            cmd.add_argument("--exact", action="store_true", help="No spare supplies at the end")
            cmd.add_argument("--steps", type=int, default=2, help="Maximum line edits")
            cmd.add_argument("--checks", type=int, default=1000, help="Candidate evaluation limit")
        if name == "apply":
            cmd.add_argument(
                "--choose", type=int, required=True, help="Option number starting at 1"
            )
        if name == "manual":
            cmd.add_argument("edits", nargs="+", metavar="SKU=COUNT")
    return cli.parse_args()


def money(pence):
    return f"£{pence / 100:.2f}"


def display(report):
    base, stats = report["baseline"], report["stats"]
    invoices = stats["output_reads"] - stats.get("staged_skips", 0)
    print(
        f"Current {money(base['total'])}  |  {base['GUIDE']} workbooks  |  shipping {money(base['shipping'])}"
    )
    print(
        f"{report['status']}  |  {report['stop']}  |  "
        f"evaluations {stats['evaluations']}  |  invoices including replay {invoices}"
    )
    if report["plans"]:
        print(
            " #   score    total    pads  pens  inks   packs  discount    set quantities in order"
        )
    for i, plan in enumerate(report["plans"], 1):
        end = base | {k: v["after"] for k, v in plan["effects"].items()}
        edits = (
            " then ".join(f"{a['sku']}={a['quantity']}" for a in plan["actions"]) or "keep basket"
        )
        print(
            f"{i:2}   {plan['cost']:5}  {money(end['total']):>8}  {end['PAD']:5} {end['PEN']:5} {end['INK']:5}   {end['packs']:5}  {money(sum(end['discounts'].values())):>8}    {edits}"
        )
    if not report["exhaustive"]:
        print("Search stopped early. Other or cheaper options may exist.")
    elif report["status"] == "unreachable":
        print(
            "No qualifying basket within these edit limits. Try more edits or change the request."
        )


def main():
    a = arguments()
    if a.cmd == "init":
        a.db.touch(exist_ok=False)
        app.boot(a.db)
        app.seed()
        print(f"Created {a.db}")
        return
    if a.cmd in ("show", "manual"):
        connect(a.db).close()
        app.boot(a.db)
        import native

        with app.store_clock():
            if a.cmd == "manual":
                native.submit({k: int(v) for k, v in (item.split("=", 1) for item in a.edits)})
            print(json.dumps(native.receipt(), indent=2))
        return

    app.boot(":memory:")
    import adapter

    import inverse

    with closing(connect(a.db)) as db:
        if a.cmd == "preview":
            if a.people < 1:
                raise ValueError("The workshop needs at least one attendee")
            if a.report.exists():
                raise FileExistsError(f"Choose a new report path. {a.report} exists")
            params = request(a.budget, a.people, a.steps, a.checks, a.exact)
            start = time.perf_counter()
            report = inverse.preview(db, adapter, **params)
            seconds = time.perf_counter() - start
            with a.report.open("x") as out:
                json.dump(report, out, indent=2)
                out.write("\n")
            display(report)
            print(f"Preview took {seconds:.3f}s. Full steps and effects saved in {a.report}")
        else:
            plans = json.loads(a.report.read_text())["plans"]
            if not 1 <= a.choose <= len(plans):
                raise ValueError("Pick an existing option by number")
            try:
                receipt = inverse.apply(db, adapter, plans[a.choose - 1])
            except inverse.InvalidPlan as exc:
                raise ValueError(f"{exc}. No changes applied. Preview again.") from exc
            print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, sqlite3.Error) as error:
        sys.exit(str(error))
