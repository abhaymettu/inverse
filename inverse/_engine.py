"""Search and execution. Only a successful locked replay can commit."""

import json
from collections import Counter
from dataclasses import dataclass
from heapq import heappop, heappush

from . import _store as sql
from ._conditions import goal, request, violations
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


class _ReadLimit(Exception):
    """Stop searching with enough budget left for the selected replay."""


def _frontier(hits):
    """Summarize strictly better costs as more steps become available."""
    cheapest = {}
    for node in hits:
        depth = len(node.path)
        cheapest[depth] = min(cheapest.get(depth, node.cost), node.cost)
    tradeoffs = []
    for steps, penalty in sorted(cheapest.items()):
        if not tradeoffs or penalty < tradeoffs[-1]["cost"]:
            tradeoffs.append({"steps": steps, "cost": penalty})
    return tradeoffs


@dataclass
class Node:
    path: tuple
    states: tuple[str, ...]
    view: dict
    cost: int
    writes: set

    @property
    def state(self):
        return self.states[-1]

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
    if violations(initial, spec):
        raise StalePlan("Initial state violates a stepwise condition")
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
        if not matches(after, fixed) or violations(after, spec):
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
    if not goal(view, spec):
        raise StalePlan("Replay missed the requested output")
    effects = changed(initial, view)
    plan = {
        "version": 2 if "where" in spec or "always" in spec else 1,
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
    if plan.get("version") not in (1, 2) or digest(body) != plan.get("id"):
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
    def __init__(self, base, app, spec, strategy, baseline, reads, depth, budget, limit, read_cap):
        self.base, self.app = base, app
        self.spec, self.strategy = spec, strategy
        self.baseline = baseline
        self.fixed = {k: baseline[k] for k in spec["preserve"]}
        self.depth, self.budget, self.limit = depth, budget, limit
        self.guide = Guide(baseline, spec, reads)
        self.root_id = sql.State(base).id
        self.views = {self.root_id: baseline}
        self.read_cap = read_cap
        self.reserve_for = None
        self.current_path = ()
        self.stats = {
            "evaluations": 0,
            "action_executions": 0,
            "search_reads": 1,
            "replay_reads": 0,
            "observation_cache_hits": 0,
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
        if goal(node.view, self.spec):
            self.hits[node.state] = node
            # Protect the best affordable plan. An expensive new discovery
            # cannot displace a verified option unless replay still fits.
            if (
                self.read_cap is not None
                and self.stats["search_reads"] + len(node.path) + 1 <= self.read_cap
                and (self.reserve_for is None or node.rank() < self.reserve_for.rank())
            ):
                self.reserve_for = node
        return len(node.path) < self.depth

    def _view(self, db, state):
        # The key covers hidden state and the schema. Equal outputs, equal
        # actions or a different ordering of steps establish no equivalence.
        if state in self.views:
            self.stats["observation_cache_hits"] += 1
            return self.views[state]
        reserved = 1 + len(self.reserve_for.path) if self.reserve_for is not None else 0
        if self.read_cap is not None and self.stats["search_reads"] + reserved >= self.read_cap:
            raise _ReadLimit
        self.stats["search_reads"] += 1
        view, _ = sql.observe(db, self.app)
        self.views[state] = view
        return view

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
            state = sql.State(db).id
            view = self._view(db, state)
            effects = changed(self.baseline, view)
            failed = violations(view, self.spec)
            violated = bool(failed) or not matches(view, self.fixed)
            if not node.path and self.strategy == "guided":
                self.guide.learn(key, effects, trace, violated)
            if violated:
                self.stats["preservation_failures"] += 1
                for i in failed:
                    self.obstacles[f"always[{i}] failed"] += 1
                for name in self.fixed.keys() & effects.keys():
                    self.obstacles[f"Would change {name}"] += 1
                return None
            child = Node(
                node.path + (key,),
                node.states + (state,),
                view,
                cost(effects, self.spec["minimize"]),
                trace.writes,
            )
            if self._accept(child):
                return child, self._actions(db)
        return None

    def run(self):
        failed = violations(self.baseline, self.spec)
        if failed:
            for i in failed:
                self.obstacles[f"Initial always[{i}] failed"] += 1
            return self._result(True)
        with sql.snapshot(self.base) as work:
            try:
                return self._search(work)
            except _ReadLimit:
                return self._result(False, "observations")

    def _search(self, work):
        root = Node((), (self.root_id,), self.baseline, 0, set())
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
            extensions = sum(len(keys) for _, keys in pending)
            if (
                self.depth == 2
                and extensions <= self.budget - self.stats["evaluations"]
                and (
                    self.read_cap is None
                    or self.read_cap >= self.stats["search_reads"] + extensions + 3 * self.limit
                )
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

    def _result(self, exhaustive, stop="budget"):
        plans = []
        for hit in sorted(self.hits.values(), key=Node.rank):
            if len(plans) == self.limit:
                break
            count = len(hit.path)
            used = self.stats["search_reads"] + self.stats["replay_reads"]
            if self.read_cap is not None and used + 1 + count > self.read_cap:
                exhaustive, stop = False, "observations"
                continue
            with sql.snapshot(self.base) as db, sql.transaction(db):
                plan = _replay(db, self.app, self.spec, hit.path)
            self.stats["action_executions"] += count
            self.stats["replay_executions"] += count
            self.stats["action_lists"] += count
            self.stats["replay_reads"] += 1 + count
            if plan["baseline_view"] != digest(self.baseline):
                raise AdapterError("Inconsistent initial observations. Check adapter determinism.")
            for i, step in enumerate(plan["steps"], start=1):
                expected = changed(self.views[hit.states[i - 1]], self.views[hit.states[i]])
                if step["state"] != hit.states[i] or encode(step["effects"]) != encode(expected):
                    raise AdapterError(
                        f"Inconsistent forward replay at step {i}. Check adapter determinism."
                    )
            plans.append(plan)
        return {
            "status": "found" if plans else ("unreachable" if exhaustive else "unknown"),
            "exhaustive": exhaustive,
            "stop": "exhausted" if exhaustive else stop,
            "frontier": _frontier(self.hits.values()),
            "bounds": {
                "max_steps": self.depth,
                "max_evaluations": self.budget,
                "max_observations": self.read_cap,
                "limit": self.limit,
                "strategy": self.strategy,
            },
            "baseline": self.baseline,
            "request": self.spec,
            "stats": self.stats
            | {
                "output_reads": self.stats["search_reads"] + self.stats["replay_reads"],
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
    target=None,
    where=(),
    always=(),
    preserve=(),
    minimize=None,
    max_steps=3,
    max_evaluations=1000,
    max_observations=None,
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
    if max_observations is not None and (type(max_observations) is not int or max_observations < 1):
        raise ValueError("max_observations must be a positive integer or None")
    if strategy not in ("guided", "breadth"):
        raise ValueError("strategy must be guided or breadth")
    with sql.snapshot(db) as base:
        baseline, reads = sql.observe(base, app)
        spec = request(baseline, target, preserve, minimize, where, always)
        return _Search(
            base,
            app,
            spec,
            strategy,
            baseline,
            reads,
            max_steps,
            max_evaluations,
            limit,
            max_observations,
        ).run()
