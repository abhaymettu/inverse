"""Declarative view predicates. Only JSON operands, never executable expressions."""

import json
from datetime import date
from fractions import Fraction

from ._data import encode, matches, validate

OPS = ("==", "!=", "<", "<=", ">", ">=")


def number(value):
    if type(value) in (float, int):
        return Fraction(str(value))
    return None


def day(value):
    if type(value) is str and len(value) == 10:
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed.toordinal()
        except ValueError:
            pass
    return None


def scalar(value):
    """Coerce for prioritization only. Validation keeps dates separate from numbers."""
    return day(value) if type(value) is str else number(value)


def fields(clause):
    keys = {clause["field"]} if "field" in clause else set(clause["terms"])
    if "other" in clause:
        keys.add(clause["other"])
    return keys


def _left(clause, value):
    if "field" in clause:
        return value(clause["field"])
    total = 0
    for name, coeff in clause["terms"].items():
        item = value(name)
        if item is None:
            return None
        total += number(coeff) * item
    return total


def _right(clause, value, literal):
    return value(clause["other"]) if "other" in clause else literal(clause["value"])


def _operands(view, clause):
    """Return a comparable pair, or None for a missing or mistyped operand."""
    if fields(clause) - view.keys():
        return None
    if "field" in clause:
        a = view[clause["field"]]
        b = _right(clause, view.get, lambda v: v)
        if clause["op"] in ("==", "!="):
            return encode(a), encode(b)
        if day(a) is not None and day(b) is not None:
            return day(a), day(b)
        a, b = number(a), number(b)
    else:

        def numeric(name):
            return number(view[name])

        a = _left(clause, numeric)
        b = _right(clause, numeric, number)
    return None if a is None or b is None else (a, b)


def holds(view, clause):
    pair = _operands(view, clause)
    if pair is None:
        return False
    a, b = pair
    op = clause["op"]
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if op == "<=":
        return a <= b
    if op == ">=":
        return a >= b
    if op == "<":
        return a < b
    if op == ">":
        return a > b
    raise ValueError("Invalid comparison operator")


def goal(view, spec):
    return matches(view, spec["target"]) and all(holds(view, c) for c in spec.get("where", ()))


def violations(view, spec):
    return [i for i, c in enumerate(spec.get("always", ())) if not holds(view, c)]


def _clauses(name, clauses, baseline):
    if type(clauses) not in (list, tuple):
        raise ValueError(f"{name} must be a list of conditions")
    clauses = list(clauses)
    validate(clauses)
    for i, c in enumerate(clauses):
        label = f"{name}[{i}]"
        if (
            type(c) is not dict
            or len(c) != 3
            or c.get("op") not in OPS
            or ("field" in c) == ("terms" in c)
            or ("value" in c) == ("other" in c)
        ):
            raise ValueError(f"{label} requires field or terms, op, and value or other")
        if any(type(c[key]) is not str for key in ("field", "other") if key in c):
            raise ValueError(f"{label} requires observation names as strings")
        if "terms" in c:
            terms = c["terms"]
            if (
                type(terms) is not dict
                or not terms
                or any(number(v) is None for v in terms.values())
            ):
                raise ValueError(f"{label} needs a nonempty map of numeric coefficients")
        missing = fields(c) - baseline.keys()
        if missing:
            raise ValueError(f"{label} unknown observations: {sorted(missing)}")
        if _operands(baseline, c) is None:
            raise ValueError(f"{label} requires comparable numbers or two YYYY-MM-DD dates")
    return clauses


def request(baseline, target, preserve, minimize, where, always):
    where = _clauses("where", where, baseline)
    always = _clauses("always", always, baseline)
    if target is None:
        target = {}
    if type(target) is not dict or not (target or where):
        raise ValueError("Supply a nonempty target object or final where conditions")
    if type(preserve) not in (list, tuple) or not all(type(k) is str for k in preserve):
        raise ValueError("preserve must be a list of observation names")
    if minimize is None:
        desired = target.keys() | {c["field"] for c in where if "field" in c}
        minimize = {k: 1 for k in baseline if k not in desired}
    if type(minimize) is not dict or any(type(w) is not int or w < 0 for w in minimize.values()):
        raise ValueError("minimize must map observation names to nonnegative integer weights")
    spec = {"target": target, "preserve": sorted(set(preserve)), "minimize": minimize}
    if where:
        spec["where"] = where
    if always:
        spec["always"] = always
    validate(spec)
    missing = (target.keys() | set(preserve) | minimize.keys()) - baseline.keys()
    if missing:
        raise ValueError(f"Unknown observations: {sorted(missing)}")
    return json.loads(encode(spec))


def residual(clause, baseline, predict, guess):
    """Scaled distance of a predicted view to a relation, never an eligibility test."""
    op = clause["op"]
    a = _left(clause, predict)
    b = _right(clause, predict, scalar)
    if a is None or b is None:
        if "field" in clause and op in ("==", "!="):
            equal = encode(guess(clause["field"])) == encode(_right(clause, guess, lambda v: v))
            return int(equal != (op == "=="))
        return 1
    delta = a - b
    if op == "!=":
        return int(delta == 0)
    if op in ("<", ">") and delta == 0:
        return 1
    if op in (">", ">="):
        delta = min(delta, 0)
    elif op in ("<", "<="):
        delta = max(delta, 0)

    def initial(name):
        return scalar(baseline[name])

    left = _left(clause, initial)
    right = _right(clause, initial, scalar)
    scale = 1 if left is None or right is None else max(1, abs(left - right))
    return abs(delta) / scale
