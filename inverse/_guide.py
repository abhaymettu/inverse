"""Guess a useful *order* for legal edges. No guess ever removes an edge."""

from dataclasses import dataclass
from datetime import date
from fractions import Fraction

from ._data import cost, encode


def number(value):
    if type(value) in (float, int):
        return Fraction(str(value))
    if type(value) is str and len(value) == 10:
        try:
            return Fraction(date.fromisoformat(value).toordinal())
        except ValueError:
            pass
    return None


def overlap(writes, reads):
    # An insert/delete affects row existence, and COUNT(*) can read a whole table.
    return any(t == u and (not a or not b or a == b) for t, a in writes for u, b in reads)


@dataclass
class Sample:
    effects: dict
    reads: set
    writes: set


class Guide:
    def __init__(self, baseline, target, weights, reads, fixed):
        self.baseline = baseline
        self.target = target
        self.weights = weights
        self.view_reads = reads
        self.fixed = fixed
        self.samples = {}
        self.useful_reads = set()

    def learn(self, key, effects, trace):
        self.samples[key] = Sample(effects, trace.reads, trace.writes)
        if effects.keys() & self.target.keys():
            self.useful_reads.update(trace.reads)

    def residual(self, view, effects):
        """Try composing measured singleton effects with the current forward view."""
        distance = 0
        for name, goal in self.target.items():
            change = effects.get(name, {})
            if change and "after" not in change:
                distance += 1
                continue
            guess = change.get("after", view.get(name))
            if name not in view and not change:
                distance += 1
                continue
            here, want = number(view.get(name)), number(goal)
            start, end = number(self.baseline[name]), number(guess)
            if None not in (here, want, start, end):
                predicted = here + end - start if change else here
                distance += abs(want - predicted) / max(1, abs(want - start))
            else:
                distance += int(encode(guess) != encode(goal))
        return distance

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
            bool(self.fixed.keys() & effects.keys()),
            conflict,
            distance != 0,
            -int(upstream),
            -int(relevant) - int(parent_relevant),
            node.cost + cost(effects, self.weights),
            distance,
            sample is not None,
            len(node.path),
        )
