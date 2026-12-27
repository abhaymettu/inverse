"""Independent Oscar-specific alternative. No Inverse code or saved reports."""

import time
from collections import deque

import app


def search(budget, people, steps, exact=False):
    """Find shortest paths to unique baskets, pruning pack counts before pricing."""
    start = time.perf_counter()
    basket = app.basket()
    lines = list(basket.all_lines())
    codes = [line.product.upc for line in lines]
    sizes = [int(code.split("-")[1]) for code in codes]
    stock = [line.stockrecord.net_stock_level for line in lines]
    base = tuple(line.quantity for line in lines)
    queue = deque([(base, [])])
    seen = {base}
    best = {}
    prices = {}
    blocked = 0
    while queue:
        counts, path = queue.popleft()
        coverage = {
            kind: sum(
                q * s for q, s, code in zip(counts, sizes, codes) if code.startswith(kind + "-")
            )
            for kind in ("PAD", "PEN", "INK")
        }
        if min(coverage.values()) < people:
            continue
        # All other data is static in this shop. Reuse stock and strategy
        # objects, but always clear Oscar's per-line offer allocations.
        for line, count in zip(lines, counts):
            line.quantity = count
            line.clear_discount()
        _, fee, total = app.price(basket)
        value = int(total.incl_tax * 100)
        prices[counts] = value
        if fee.incl_tax:
            blocked += 1
            continue
        if value <= budget and (not exact or max(coverage.values()) == people):
            choice = {"total": value, **coverage}
            key = tuple(choice.values())
            score = 3 * len(path) + abs(sum(counts) - sum(base))
            if key not in best or score < best[key]["cost"]:
                best[key] = {"cost": score, "choice": choice, "actions": path}
        if len(path) < steps:
            for i, code in enumerate(codes):
                if code.startswith("GUIDE-"):
                    continue
                for new in range(1, stock[i] + 1):
                    nxt = counts[:i] + (new,) + counts[i + 1 :]
                    if nxt not in seen:
                        seen.add(nxt)
                        queue.append((nxt, path + [{"sku": code, "quantity": new}]))
    elapsed = time.perf_counter() - start
    return {
        "invoices": len(prices),
        "freight_blocked": blocked,
        "seconds": round(elapsed, 4),
        "plans": sorted(best.values(), key=lambda p: (p["cost"], p["choice"]["total"])),
    }
