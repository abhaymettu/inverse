"""The normal basket update and receipt. No Inverse imports or connection bridge."""

import app


def submit(quantities):
    from django.db import transaction
    from oscar.apps.basket.formsets import BasketLineFormSet

    with transaction.atomic():
        b = app.basket()
        lines = b.lines.select_related("product", "stockrecord").order_by("id")
        size = len(lines)
        if set(quantities) - {line.product.upc for line in lines}:
            raise ValueError("Unknown product code")
        data = {"form-TOTAL_FORMS": size, "form-INITIAL_FORMS": size}
        for i, line in enumerate(lines):
            qty = quantities.get(line.product.upc, line.quantity)
            if type(qty) is not int or qty < 1:
                raise ValueError("Every line must keep at least one pack")
            data[f"form-{i}-id"] = line.pk
            data[f"form-{i}-quantity"] = qty
        formset = BasketLineFormSet(b.strategy, data=data, queryset=lines)
        if not formset.is_valid():
            raise ValueError(f"{formset.errors} {formset.non_form_errors()}")
        formset.save()


def receipt():
    b, freight, total = app.invoice()
    return {
        "quantities": {line.product.upc: line.quantity for line in b.all_lines()},
        "subtotal": str(b.total_incl_tax_excl_discounts),
        "offers": {d["name"]: str(d["discount"]) for d in b.offer_discounts},
        "freight": str(freight.incl_tax),
        "total": str(total.incl_tax),
        "currency": total.currency,
    }
