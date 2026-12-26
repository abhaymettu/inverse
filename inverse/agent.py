"""Host-bound JSON tools. The agent selects a plan ID, never an action payload."""

import json

from . import _store as sql
from ._data import InvalidPlan, encode, validate
from ._engine import apply, preview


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


class Agent:
    """One session per connection and caller. A fresh preview replaces the selection."""

    def __init__(self, db, app, *, allow_apply=False, max_steps=3, max_evaluations=1000, limit=3):
        self.db, self.app = db, app
        if type(allow_apply) is not bool:
            raise ValueError("allow_apply must be a boolean")
        self.allow_apply = allow_apply
        self._pending = {}
        self.bounds = {"max_steps": max_steps, "max_evaluations": max_evaluations, "limit": limit}
        if any(type(v) is not int or v < int(k == "limit") for k, v in self.bounds.items()):
            raise ValueError("Invalid session bounds")

    def tools(self):
        """Return provider-neutral function definitions with JSON Schema parameters."""
        result = [
            _tool("inverse_observe", "Read the current named observations.", {}),
            _tool(
                "inverse_preview",
                "Find isolated alternatives. Only exhaustive results settle the stated depth.",
                {
                    "target": {
                        "type": "object",
                        "minProperties": 1,
                        "description": "Required final values by observation name.",
                    },
                    "preserve": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Names to keep unchanged at each step.",
                    },
                    "minimize": {
                        "type": "object",
                        "additionalProperties": {"type": "integer", "minimum": 0},
                        "description": "Penalty per changed name in the final view.",
                    },
                    **{
                        k: {"type": "integer", "minimum": int(k == "limit"), "maximum": v}
                        for k, v in self.bounds.items()
                    },
                },
                ["target"],
            ),
        ]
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
            if "target" not in arguments or arguments.keys() - (
                self.bounds.keys() | {"target", "preserve", "minimize"}
            ):
                raise ValueError("Invalid preview parameters")
            for key, maximum in self.bounds.items():
                requested = arguments.get(key, maximum)
                if type(requested) is not int or requested > maximum:
                    raise ValueError(f"{key} must be an integer <= {maximum}")
            result = preview(self.db, self.app, **(self.bounds | arguments))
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
