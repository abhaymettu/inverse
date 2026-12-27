"""One integration for any quantity goal on the disposable Oscar basket."""

from collections import Counter
from contextlib import contextmanager

import app
from django.db import connections
from oscar.apps.basket.forms import BasketLineForm

import inverse


@contextmanager
def on_snapshot(db):
    # Run the ORM on the engine's actual SQLite connection. Do not let the
    # wrapper open, commit or close a second connection or retain models.
    previous = connections["default"]
    local = previous.copy()
    local.connection = db
    local.autocommit = True
    connections["default"] = local
    try:
        with app.store_clock():
            yield
    finally:
        connections["default"] = previous
        local.connection = None


def pence(value):
    if value * 100 != int(value * 100):
        raise ValueError("Sub-penny amount")
    return int(value * 100)


def observe(db):
    with on_snapshot(db):
        b = app.basket()
        capacities = Counter()
        counts = {"packs": b.num_items}
        for line in b.all_lines():
            sku = line.product.upc
            kind, size = sku.split("-")
            capacities[kind] += int(size) * line.quantity
            counts[sku] = line.quantity

    def finish():
        with on_snapshot(db):
            _, shipping, total = app.price(b)
            return {
                "total": pence(total.incl_tax),
                "goods": pence(b.total_incl_tax_excl_discounts),
                "shipping": pence(shipping.incl_tax),
                "discounts": {d["name"]: pence(d["discount"]) for d in b.offer_discounts},
            }

    return inverse.staged(counts | capacities, finish)


def actions(db):
    with on_snapshot(db):
        b = app.basket()
        if not b.can_be_edited:
            return []
        # Store policy keeps a positive quantity of each existing SKU.
        return [
            {"sku": line.product.upc, "quantity": qty}
            for line in b.all_lines()
            for qty in range(1, line.stockrecord.net_stock_level + 1)
            if qty != line.quantity
        ]


def edit(sku, quantity):
    b = app.basket()
    line = b.lines.select_related("product", "stockrecord").get(product__upc=sku)
    form = BasketLineForm(b.strategy, data={"quantity": quantity}, instance=line)
    if not form.is_valid():
        raise inverse.Rejected(form.errors.as_text())
    form.save()


def apply(db, action):
    with on_snapshot(db):
        edit(**action)
