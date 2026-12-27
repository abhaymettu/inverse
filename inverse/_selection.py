"""Allocate fresh replays among observed alternatives, independently of search order."""


def select(ranked, limit, remaining, work=None):
    """Return the preferred affordable paths and whether they equal the unrestricted top list."""
    ideal = {}
    for hit in ranked:
        ideal.setdefault(hit.group, hit)
        if len(ideal) == limit:
            break

    def capacity(count):
        return remaining if work is None else work.capacity(remaining, count)

    available = capacity(len(ideal))
    if available is None or sum(h.reads for h in ideal.values()) <= available:
        return list(ideal.values()), True

    # Never trade away the best individually affordable choice just to show more.
    first = next((h for h in ranked if h.reads <= capacity(1)), None)
    if first is None:
        return [], False
    chosen = {first.group: first}
    if limit == 1:
        return [first], False

    # Each additional group costs at least its shortest replay. Packing these
    # minima in order proves how many distinct choices can accompany the first.
    shortest = {}
    for hit in ranked:
        if hit.group != first.group:
            shortest[hit.group] = min(shortest.get(hit.group, hit.reads), hit.reads)
    used = first.reads
    slots = {}
    for group in sorted(shortest, key=shortest.get):
        size = shortest[group]
        if len(slots) == limit - 1 or used + size > capacity(2 + len(slots)):
            break
        slots[group] = size
        used += size
    slack = capacity(1 + len(slots)) - used

    # Fill that many slots in rank order. A candidate can take its own slot or
    # displace the longest remaining one. Either way the other slots are still
    # the cheapest possible completion. Spend only slack on longer paths.
    by_size = list(slots)
    for hit in ranked:
        if not slots:
            break
        if hit.group in chosen:
            continue
        while by_size[-1] not in slots:
            by_size.pop()
        slot = hit.group if hit.group in slots else by_size[-1]
        extra = hit.reads - slots[slot]
        if extra <= slack:
            chosen[hit.group] = hit
            del slots[slot]
            slack -= extra
    return list(chosen.values()), False
