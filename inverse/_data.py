"""The JSON boundary shared by the library and tools."""

import json
from hashlib import sha256
from math import isfinite


class Rejected(Exception):
    """An expected refusal by an application's operation."""


class InvalidPlan(ValueError):
    """The selected plan is incomplete, unrecognized or has been edited."""


class StalePlan(InvalidPlan):
    """The database, permitted actions or replay no longer match the preview."""


class AdapterError(RuntimeError):
    """The adapter broke the forward contract."""


def validate(value):
    if type(value) in (type(None), str, bool, int):
        return
    if type(value) is float and isfinite(value):
        return
    if type(value) is list:
        for item in value:
            validate(item)
        return
    if type(value) is dict and all(type(k) is str for k in value):
        for item in value.values():
            validate(item)
        return
    raise ValueError("Expected finite JSON values and string object keys")


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha256(encode(value).encode()).hexdigest()


def changed(before, after):
    # Membership distinguishes removing a field from assigning null. Comparing
    # wire values also keeps True distinct from 1.
    return {
        key: ({"before": before[key]} if key in before else {})
        | ({"after": after[key]} if key in after else {})
        for key in sorted(before.keys() | after.keys())
        if key not in before or key not in after or encode(before[key]) != encode(after[key])
    }


def matches(view, target):
    return all(k in view and encode(view[k]) == encode(v) for k, v in target.items())


def cost(effects, weights):
    return sum(weights.get(k, 0) for k in effects)
