"""Compare identical requests against Oscar forms and a direct quantity search."""

from contextlib import closing
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

import app
import batch
import native
from request import request
from workshop import connect

import inverse

CASES = [
    (20500, 24, 2, False),
    (21000, 30, 2, True),
    (20400, 30, 2, False),
    (19500, 18, 2, False),
    (19500, 24, 3, False),
]


def outcomes(plans):
    return sorted(
        (p["cost"], *[p["choice"][k] for k in ("total", "PAD", "PEN", "INK")]) for p in plans
    )


def cross_check(plan, baseline):
    """Submit final quantities on Django's own connection. Undo each trial."""
    from django.db import transaction

    expected = baseline | {k: v["after"] for k, v in plan["effects"].items()}
    with transaction.atomic():
        native.submit({a["sku"]: a["quantity"] for a in plan["actions"]})
        receipt = native.receipt()
        assert receipt["currency"] == "GBP"
        for key, field in (("total", "total"), ("subtotal", "goods"), ("freight", "shipping")):
            assert Decimal(receipt[key]) * 100 == expected[field]
        assert {k: Decimal(v) * 100 for k, v in receipt["offers"].items()} == expected["discounts"]
        assert receipt["quantities"] == {k: v for k, v in expected.items() if "-" in k}
        transaction.set_rollback(True)


def measure(db, adapter, params, eager):
    def complete(first, finish):
        return first | finish()

    observe = complete if eager else inverse.staged
    start = perf_counter()
    with (
        patch.object(inverse, "staged", observe),
        patch.object(app, "price", wraps=app.price) as price,
    ):
        report = inverse.preview(db, adapter, **params)
    stats = report["stats"]
    assert price.call_count == stats["output_reads"] - stats.get("staged_skips", 0)
    return report, price.call_count, perf_counter() - start


def compare(path):
    app.boot(path)
    app.seed()
    import adapter
    from django.db import connection

    with closing(connection), closing(connect(path)) as db, app.store_clock():
        print("pence people edits exact choices | invoices (seconds): eager / staged / direct")
        for budget, people, steps, exact in CASES:
            params = request(budget, people, steps, exact=exact)
            plain, full, t1 = measure(db, adapter, params, True)
            report, calls, t2 = measure(db, adapter, params, False)
            rival = batch.search(budget, people, steps, exact)
            assert report["exhaustive"] and plain["exhaustive"]
            assert report["plans"] == plain["plans"]
            assert outcomes(report["plans"]) == outcomes(rival["plans"])
            freight = "Would change shipping"
            fewer = plain["obstacles"].get(freight, 0) - report["obstacles"].get(freight, 0)
            for plan in report["plans"]:
                cross_check(plan, report["baseline"])
            print(
                budget,
                people,
                steps,
                exact,
                len(report["plans"]),
                f"| {full} ({t1:.3f}) / {calls} ({t2:.3f}) / "
                f"{rival['invoices']} ({rival['seconds']:.3f}) | "
                f"replay {report['stats']['replay_reads']}, unmeasured freight failures {fewer}",
                flush=True,
            )


if __name__ == "__main__":
    with TemporaryDirectory() as root:
        compare(Path(root) / "sample.sqlite")
