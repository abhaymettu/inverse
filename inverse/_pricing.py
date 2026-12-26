"""Integer charges on terminal changes and on actual operations."""

import json
from math import ceil

from . import _store as sql
from ._conditions import day, number, scalar
from ._data import AdapterError, StalePlan, encode, matches, validate


def _points(value):
    return type(value) is int and value >= 0


def prepare(spec, baseline, app, action_costs, max_cost, distinct_by):
    for name, rate in spec["minimize"].items():
        if _points(rate):
            continue
        if (
            type(rate) is not dict
            or set(rate) != {"per_unit"}
            or not _points(rate["per_unit"])
            or not rate["per_unit"]
        ):
            raise ValueError("Expected a nonnegative integer or a positive per_unit rate")
        if scalar(baseline[name]) is None:
            raise ValueError(f"per_unit requires a number or YYYY-MM-DD date for {name}")
    if max_cost is not None:
        if not _points(max_cost):
            raise ValueError("max_cost must be a nonnegative integer")
        spec["max_cost"] = max_cost
    if action_costs is not None:
        if action_costs == "app":
            if not callable(getattr(app, "action_cost", None)):
                raise ValueError('action_costs="app" requires app.action_cost(db, action)')
        else:
            if type(action_costs) not in (tuple, list) or not action_costs:
                raise ValueError("action_costs must be a nonempty rule list or 'app'")
            action_costs = list(action_costs)
            validate(action_costs)
            for rule in action_costs:
                if (
                    type(rule) is not dict
                    or set(rule) != {"match", "cost"}
                    or type(rule["match"]) is not dict
                    or not _points(rule["cost"])
                ):
                    raise ValueError("Each rule requires a match object and a nonnegative cost")
        spec["action_costs"] = json.loads(encode(action_costs))
    if distinct_by is not None:
        if distinct_by not in ("view", "changes"):
            if (
                type(distinct_by) not in (list, tuple)
                or not distinct_by
                or any(type(k) is not str or k not in baseline for k in distinct_by)
            ):
                raise ValueError("distinct_by requires observation names, 'view' or 'changes'")
            distinct_by = sorted(set(distinct_by))
        spec["distinct_by"] = distinct_by


def version(spec):
    if {"max_cost", "action_costs", "distinct_by"} & spec.keys() or any(
        type(v) is dict for v in spec["minimize"].values()
    ):
        return 3
    return 2 if "where" in spec or "always" in spec else 1


def penalties(effects, weights):
    """None means an unpriceable terminal value. A later step can still restore it."""
    result = {}
    for name, change in effects.items():
        rate = weights.get(name, 0)
        if type(rate) is dict:
            before, after = change["before"], change.get("after")
            measure = day if type(before) is str else number
            end = measure(after)
            if end is None:
                return None
            rate = ceil(abs(end - measure(before)) * rate["per_unit"])
        if rate:
            result[name] = rate
    return result


def quote(db, app, spec, key):
    rules = spec.get("action_costs")
    if not rules:
        return 0
    action = json.loads(key)
    if rules == "app":
        provider = getattr(app, "action_cost", None)
        if not callable(provider):
            raise StalePlan("The application no longer provides operation quotes")
        with sql.access(db):
            fee = provider(db, action)
        if not _points(fee):
            raise AdapterError("action_cost must return a nonnegative integer")
        return fee
    return sum(rule["cost"] for rule in rules if matches(action, rule["match"]))


def over_limit(spec, amount):
    return "max_cost" in spec and amount > spec["max_cost"]


def choice(by, view, effects):
    if by == "changes":
        return sorted(effects)
    if by == "view":
        return view
    return {name: view[name] for name in by if name in view}
