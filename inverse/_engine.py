"""Search and execution. Only a successful locked replay can commit."""

import json
from collections import Counter
from dataclasses import dataclass
from heapq import heappop, heappush

from . import _store as sql
from ._data import (
    AdapterError,
    InvalidPlan,
    Rejected,
    StalePlan,
    changed,
    cost,
    digest,
    encode,
    matches,
    validate,
)
from ._guide import Guide


def _request(baseline, target, preserve, minimize):
    if type(target) is not dict or not target:
        raise ValueError("target must be a nonempty object of exact desired values")
    if type(preserve) not in (list, tuple) or not all(type(k) is str for k in preserve):
        raise ValueError("preserve must be a list of observation names")
    if minimize is None:
        minimize = {k: 1 for k in baseline if k not in target}
    if type(minimize) is not dict or any(type(w) is not int or w < 0 for w in minimize.values()):
        raise ValueError("minimize must map observation names to nonnegative integer weights")
    spec = {"target": target, "preserve": sorted(set(preserve)), "minimize": minimize}
    validate(spec)
    missing = (target.keys() | set(preserve) | minimize.keys()) - baseline.keys()
    if missing:
        raise ValueError(f"Unknown observations: {sorted(missing)}")
    return json.loads(encode(spec))


@dataclass
class Node:
    path: tuple
    state: str
    view: dict
    cost: int
    writes: set

    def rank(self):
        return self.cost, len(self.path), self.path


def _replay(db, app, spec, path, *, expected=None):
    """Execute a full plan, rebuilding its evidence from the ordinary interface."""
    start = state = sql.State(db, details=True)
    if expected and start.id != expected["snapshot"]:
        raise StalePlan("The database changed since preview")
    initial = view = sql.observe(db, app)[0]
    if expected and digest(initial) != expected["baseline_view"]:
        raise StalePlan("The initial observations changed since preview")
    fixed = {name: initial[name] for name in spec["preserve"]}
    steps = []
    for i, key in enumerate(path):
        if key not in sql.actions(db, app):
            raise StalePlan(f"Operation {i + 1} is no longer permitted")
        try:
            sql.perform(db, app, key)
        except Rejected as exc:
            raise StalePlan(f"Operation {i + 1} was rejected: {exc}") from exc
        after = sql.observe(db, app)[0]
        later = sql.State(db, details=True)
        if not matches(after, fixed):
            raise StalePlan(f"Operation {i + 1} broke a preservation constraint")
        step = {
            "effects": changed(view, after),
            "tables": state.changes(later),
            "state": later.id,
        }
        if expected and encode(step) != encode(expected["steps"][i]):
            raise StalePlan(f"Operation {i + 1} had different effects")
        steps.append(step)
        view, state = after, later
    if not matches(view, spec["target"]):
        raise StalePlan("Replay missed the requested output")
    effects = changed(initial, view)
    plan = {
        "version": 1,
        "snapshot": start.id,
        "request": spec,
        "actions": [json.loads(key) for key in path],
        "steps": steps,
        "effects": effects,
        "tables": start.changes(state),
        "cost": cost(effects, spec["minimize"]),
        "penalties": {k: spec["minimize"][k] for k in effects if spec["minimize"].get(k)},
        "final_state": state.id,
        "baseline_view": digest(initial),
    }
    plan["id"] = digest(plan)
    if expected and plan["id"] != expected["id"]:
        raise StalePlan("Replay differs from the selected preview")
    return plan


def apply(db, app, plan):
    """Commit one explicitly selected preview, or roll back the entire transaction."""
    validate(plan)
    if type(plan) is not dict:
        raise InvalidPlan("Select one plan from preview")
    body = {k: v for k, v in plan.items() if k != "id"}
    if plan.get("version") != 1 or digest(body) != plan.get("id"):
        raise InvalidPlan("Unrecognized or edited plan. Preview again.")
    with sql.transaction(db, write=True):
        verified = _replay(
            db, app, plan["request"], tuple(map(encode, plan["actions"])), expected=plan
        )
    return {
        "status": "applied",
        "id": verified["id"],
        "effects": verified["effects"],
        "tables": verified["tables"],
        "state": verified["final_state"],
    }


class _Search:
    def __init__(self, base, app, spec, strategy, baseline, reads, depth, budget, limit):
        self.base, self.app = base, app
        self.spec, self.strategy = spec, strategy
        self.baseline = baseline
        self.fixed = {k: baseline[k] for k in spec["preserve"]}
        self.depth, self.budget, self.limit = depth, budget, limit
        self.guide = Guide(baseline, spec["target"], spec["minimize"], reads, self.fixed)
        self.current_path = ()
        self.stats = {
            "evaluations": 0,
            "action_executions": 0,
            "output_reads": 1,
            "action_lists": 0,
            "replay_executions": 0,
            "duplicate_states": 0,
            "rejected": 0,
            "preservation_failures": 0,
            "prefix_executions": 0,
        }
        self.obstacles = Counter()
        self.queue = []
        self.seen = {}
        self.hits = {}

    def _actions(self, db):
        self.stats["action_lists"] += 1
        return sql.actions(db, self.app)

    def _expand(self, node, choices):
        # One heap entry per open state, carrying its remaining ranked choices.
        if not choices:
            return
        if self.strategy == "guided":
            ranked = sorted((self.guide.score(node, key), key) for key in choices)
        else:
            ranked = [((len(node.path),), key) for key in choices]
        self._enqueue(node, iter(ranked))

    def _enqueue(self, node, choices):
        item = next(choices, None)
        if item is not None:
            score, key = item
            heappush(self.queue, (score, node.path, key, node, choices))

    def _accept(self, node):
        old = self.seen.get(node.state)
        if old is not None and old <= len(node.path):
            self.stats["duplicate_states"] += 1
            return False
        self.seen[node.state] = len(node.path)
        if matches(node.view, self.spec["target"]):
            self.hits[node.state] = node
        return len(node.path) < self.depth

    def _try(self, db, node, key):
        # Reuse exactly one private parent. Every edge is rolled back, including
        # partially written rejections. Switching parents rebuilds from the
        # immutable snapshot. No frontier-sized pool of database copies.
        if self.current_path != node.path:
            if self.current_path:
                self.base.backup(db)
            with sql.transaction(db, write=True):
                for previous in node.path:
                    self.stats["action_executions"] += 1
                    self.stats["prefix_executions"] += 1
                    sql.perform(db, self.app, previous)
                if sql.State(db).id != node.state:
                    raise AdapterError("Prefix replay changed state. Check adapter determinism.")
            self.current_path = node.path
        self.stats["evaluations"] += 1
        with sql.transaction(db):
            self.stats["action_executions"] += 1
            try:
                trace = sql.perform(db, self.app, key)
            except Rejected as exc:
                self.stats["rejected"] += 1
                self.obstacles[str(exc) or "Application rejected an action"] += 1
                return None
            view, _ = sql.observe(db, self.app)
            self.stats["output_reads"] += 1
            effects = changed(self.baseline, view)
            if not node.path and self.strategy == "guided":
                self.guide.learn(key, effects, trace)
            if not matches(view, self.fixed):
                self.stats["preservation_failures"] += 1
                for name in self.fixed.keys() & effects.keys():
                    self.obstacles[f"Would change {name}"] += 1
                return None
            child = Node(
                node.path + (key,),
                sql.State(db).id,
                view,
                cost(effects, self.spec["minimize"]),
                trace.writes,
            )
            if self._accept(child):
                return child, self._actions(db)
        return None

    def run(self):
        with sql.snapshot(self.base) as work:
            return self._search(work)

    def _search(self, work):
        root = Node((), sql.State(self.base).id, self.baseline, 0, set())
        # Finish the one-operation probes before fitting continuation priorities.
        if self._accept(root):
            choices = self._actions(self.base)
            pending = []
            for key in choices:
                if self.stats["evaluations"] == self.budget:
                    return self._result(False)
                child = self._try(work, root, key)
                if child:
                    pending.append(child)
            if self.stats["evaluations"] == self.budget and any(keys for _, keys in pending):
                return self._result(False)
            # When the entire final layer fits, grouping by parent saves prefix
            # replays. No priority estimate can improve on inspecting every edge.
            if self.depth == 2 and sum(len(keys) for _, keys in pending) <= (
                self.budget - self.stats["evaluations"]
            ):
                for node, keys in pending:
                    for key in keys:
                        self._try(work, node, key)
                return self._result(True)
            for child in pending:
                self._expand(*child)
            pending.clear()
        while self.queue:
            _, _, key, node, rest = heappop(self.queue)
            if self.seen[node.state] < len(node.path):
                continue
            if self.stats["evaluations"] == self.budget:
                return self._result(False)
            self._enqueue(node, rest)
            child = self._try(work, node, key)
            if child:
                self._expand(*child)
        return self._result(True)

    def _result(self, exhaustive):
        plans = []
        for hit in sorted(self.hits.values(), key=Node.rank)[: self.limit]:
            with sql.snapshot(self.base) as db, sql.transaction(db):
                plan = _replay(db, self.app, self.spec, hit.path)
            count = len(hit.path)
            self.stats["action_executions"] += count
            self.stats["replay_executions"] += count
            self.stats["action_lists"] += count
            self.stats["output_reads"] += 1 + count
            if (
                plan["final_state"] != hit.state
                or plan["baseline_view"] != digest(self.baseline)
                or encode(plan["effects"]) != encode(changed(self.baseline, hit.view))
            ):
                raise AdapterError("Inconsistent forward replay. Check adapter determinism.")
            plans.append(plan)
        return {
            "status": "found" if plans else ("unreachable" if exhaustive else "unknown"),
            "exhaustive": exhaustive,
            "stop": "exhausted" if exhaustive else "budget",
            "bounds": {
                "max_steps": self.depth,
                "max_evaluations": self.budget,
                "limit": self.limit,
                "strategy": self.strategy,
            },
            "baseline": self.baseline,
            "request": self.spec,
            "stats": self.stats
            | {
                "states": len(self.seen),
                "solutions": len(self.hits),
                "singletons_learned": len(self.guide.samples),
            },
            "obstacles": dict(self.obstacles.most_common(10)),
            "plans": plans,
        }


def preview(
    db,
    app,
    *,
    target,
    preserve=(),
    minimize=None,
    max_steps=3,
    max_evaluations=1000,
    limit=3,
    strategy="guided",
):
    """Find distinct admissible end states and replay each returned path in isolation."""
    sql.idle(db)
    for name, value, minimum in (
        ("max_steps", max_steps, 0),
        ("max_evaluations", max_evaluations, 0),
        ("limit", limit, 1),
    ):
        if type(value) is not int or value < minimum:
            raise ValueError(f"{name} must be an integer >= {minimum}")
    if strategy not in ("guided", "breadth"):
        raise ValueError("strategy must be guided or breadth")
    with sql.snapshot(db) as base:
        baseline, reads = sql.observe(base, app)
        spec = _request(baseline, target, preserve, minimize)
        return _Search(
            base, app, spec, strategy, baseline, reads, max_steps, max_evaluations, limit
        ).run()
