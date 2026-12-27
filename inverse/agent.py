"""Host-bound JSON tools. The agent selects a plan ID, never an action payload."""

import json

from . import _store as sql
from ._conditions import OPS
from ._data import InvalidPlan, encode, validate
from ._engine import apply, preview
from ._work import check_advance_limit, rates


def _tool(name, description, properties, required=()):
    return {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
    }


def _conditions(description):
    return {
        "type": "array",
        "minItems": 1,
        "description": description,
        "items": {
            "type": "object",
            "properties": {
                "field": {"type": "string"},
                "terms": {
                    "type": "object",
                    "minProperties": 1,
                    "additionalProperties": {"type": "number"},
                    "description": "Weighted sum of numeric fields on the left.",
                },
                "op": {"enum": list(OPS)},
                "other": {"type": "string", "description": "Right-hand field name."},
                "value": {"description": "Right-hand literal, including a number or YYYY-MM-DD."},
            },
            "required": ["op"],
            "additionalProperties": False,
            "allOf": [
                {"oneOf": [{"required": ["field"]}, {"required": ["terms"]}]},
                {"oneOf": [{"required": ["other"]}, {"required": ["value"]}]},
            ],
        },
    }


def _action_costs(app):
    rules = {
        "type": "array",
        "minItems": 1,
        "description": "Sum every matching fee each time the operation runs.",
        "items": {
            "type": "object",
            "properties": {
                "match": {
                    "type": "object",
                    "description": "Exact subset of action fields. {} matches every operation.",
                },
                "cost": {"type": "integer", "minimum": 0},
            },
            "required": ["match", "cost"],
            "additionalProperties": False,
        },
    }
    if callable(getattr(app, "action_cost", None)):
        return {
            "oneOf": [rules, {"const": "app", "description": "Use the app's pre-action quote."}]
        }
    return rules


class Agent:
    """One session per connection and caller. A fresh preview replaces the selection."""

    def __init__(
        self,
        db,
        app,
        *,
        allow_apply=False,
        max_steps=3,
        max_evaluations=1000,
        max_observations=None,
        max_work=None,
        max_advance_quotes=None,
        work_costs=None,
        limit=3,
    ):
        self.db, self.app = db, app
        if type(allow_apply) is not bool:
            raise ValueError("allow_apply must be a boolean")
        self.allow_apply = allow_apply
        self._pending = {}
        self.bounds = {"max_steps": max_steps, "max_evaluations": max_evaluations, "limit": limit}
        if any(type(v) is not int or v < int(k == "limit") for k, v in self.bounds.items()):
            raise ValueError("Invalid session bounds")
        if max_observations is not None and (
            type(max_observations) is not int or max_observations < 1
        ):
            raise ValueError("max_observations must be a positive integer or None")
        self.bounds["max_observations"] = max_observations
        check_advance_limit(max_advance_quotes)
        self.bounds["max_advance_quotes"] = max_advance_quotes
        self.work_costs = rates(max_work, work_costs)
        self.bounds["max_work"] = max_work

    def tools(self):
        """Return provider-neutral function definitions with JSON Schema parameters."""
        result = [
            _tool("inverse_observe", "Read the current named observations.", {}),
            _tool(
                "inverse_preview",
                "Find distinct alternatives. Search and fresh replays share max_observations and max_work. "
                "Set max_advance_quotes=0 to price only attempted operations. "
                f"Work units per callback are {self.work_costs}. "
                "Use limit=1 to prioritize one low-cost plan. Only exhaustive results settle the stated depth.",
                {
                    "target": {
                        "type": "object",
                        "minProperties": 1,
                        "description": "Required final values by observation name.",
                    },
                    "where": _conditions("Final conditions. Use two comparisons for a range."),
                    "always": _conditions(
                        "Conditions that must hold initially and after every step."
                    ),
                    "preserve": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Names to keep unchanged at each step.",
                    },
                    "minimize": {
                        "type": "object",
                        "additionalProperties": {
                            "oneOf": [
                                {"type": "integer", "minimum": 0},
                                {
                                    "type": "object",
                                    "properties": {"per_unit": {"type": "integer", "minimum": 1}},
                                    "required": ["per_unit"],
                                    "additionalProperties": False,
                                },
                            ]
                        },
                        "description": "Charge per changed field or per unit of numeric or calendar-day change. Use {} for operation fees alone.",
                    },
                    "action_costs": _action_costs(self.app),
                    "max_cost": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Inclusive ceiling on final penalties plus all operation fees.",
                    },
                    "distinct_by": {
                        "oneOf": [
                            {"enum": ["view", "changes"]},
                            {"type": "array", "minItems": 1, "items": {"type": "string"}},
                        ],
                        "description": "One plan per final view, set of changed names, or projection onto listed observation names.",
                    },
                    **{
                        k: {
                            "type": "integer",
                            "minimum": self.work_costs["observe"]
                            if k == "max_work"
                            else int(k in ("limit", "max_observations")),
                            **({"maximum": v} if v is not None else {}),
                        }
                        for k, v in self.bounds.items()
                    },
                },
            ),
        ]
        result[1]["parameters"]["anyOf"] = [{"required": ["target"]}, {"required": ["where"]}]
        if self.allow_apply:
            result.append(
                _tool(
                    "inverse_apply",
                    "Commit the selected plan from the latest preview.",
                    {"plan_id": {"type": "string"}},
                    ["plan_id"],
                )
            )
        return result

    def call(self, name, arguments):
        """Dispatch parsed tool arguments. Errors raise and never select a fallback."""
        validate(arguments)
        if type(arguments) is not dict:
            raise ValueError("Expected a JSON object")
        if name == "inverse_observe" and not arguments:
            sql.idle(self.db)
            with sql.snapshot(self.db) as db:
                return sql.observe(db, self.app)[0]
        if name == "inverse_preview":
            self._pending.clear()
            if not ({"target", "where"} & arguments.keys()) or arguments.keys() - (
                self.bounds.keys()
                | {
                    "target",
                    "where",
                    "always",
                    "preserve",
                    "minimize",
                    "action_costs",
                    "max_cost",
                    "distinct_by",
                }
            ):
                raise ValueError("Invalid preview parameters")
            for key, maximum in self.bounds.items():
                requested = arguments.get(key, maximum)
                if maximum is None and key not in arguments:
                    continue
                if type(requested) is not int or (maximum is not None and requested > maximum):
                    raise ValueError(f"Invalid {key} for session bounds")
            result = preview(
                self.db, self.app, work_costs=self.work_costs, **(self.bounds | arguments)
            )
            self._pending = {p["id"]: encode(p) for p in result["plans"]}
            return result
        if name == "inverse_apply" and self.allow_apply:
            plan_id = arguments.get("plan_id")
            if (
                set(arguments) != {"plan_id"}
                or type(plan_id) is not str
                or plan_id not in self._pending
            ):
                raise InvalidPlan("Select one plan ID from the latest preview")
            selected = self._pending[plan_id]
            self._pending.clear()
            return apply(self.db, self.app, json.loads(selected))
        raise ValueError(f"Unavailable tool or invalid arguments: {name}")
