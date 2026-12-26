"""Guess a useful *order* for legal edges. No guess ever removes an edge."""

from dataclasses import dataclass

from ._conditions import fields, residual, scalar
from ._data import encode
from ._pricing import penalties


def overlap(writes, reads):
    # An insert/delete affects row existence, and COUNT(*) can read a whole table.
    return any(t == u and (not a or not b or a == b) for t, a in writes for u, b in reads)


@dataclass
class Sample:
    effects: dict
    reads: set
    writes: set
    violated: bool
    cost: int


class Guide:
    def __init__(self, baseline, spec, reads):
        self.baseline = baseline
        self.clauses = list(spec.get("where", ())) + [
            {"field": k, "op": "==", "value": v} for k, v in spec["target"].items()
        ]
        self.names = set().union(*(fields(c) for c in self.clauses))
        self.weights = spec["minimize"]
        self.view_reads = reads
        self.samples = {}
        self.useful_reads = set()

    def learn(self, key, effects, trace, violated, fee):
        estimate = fee + sum((penalties(effects, self.weights) or {}).values())
        self.samples[key] = Sample(effects, trace.reads, trace.writes, violated, estimate)
        if effects.keys() & self.names:
            self.useful_reads.update(trace.reads)

    def residual(self, view, effects):
        """Apply measured changes to both sides of each requested relation."""

        def guess(name):
            return effects[name].get("after") if name in effects else view.get(name)

        def predict(name):
            here = scalar(view.get(name))
            if name not in effects:
                return here
            start, end = scalar(self.baseline[name]), scalar(guess(name))
            if None in (start, end, here):
                return None
            return here + end - start

        return sum(residual(c, self.baseline, predict, guess) for c in self.clauses)

    def score(self, node, key):
        sample = self.samples.get(key)
        effects = sample.effects if sample else {}
        upstream = bool(sample and overlap(node.writes, sample.reads))
        relevant = bool(sample and overlap(sample.writes, self.view_reads | self.useful_reads))
        parent_relevant = overlap(node.writes, self.view_reads | self.useful_reads)
        # Two operations that put different values in the same priced field
        # may overwrite each other. Their deltas are less likely to compose.
        conflict = any(
            self.weights.get(name, 0)
            and name in node.view
            and encode(node.view[name]) != encode(self.baseline[name])
            and ("after" not in effect or encode(node.view[name]) != encode(effect["after"]))
            for name, effect in effects.items()
        )
        distance = self.residual(node.view, effects)
        # Prefer exact predicted hits. For imperfect guesses, measured dependencies
        # and low collateral costs are stronger evidence than small distance gains.
        return (
            bool(sample and sample.violated),
            conflict,
            distance != 0,
            -int(upstream),
            -int(relevant) - int(parent_relevant),
            node.cost + (sample.cost if sample else 0),
            distance,
            sample is not None,
            len(node.path),
        )
