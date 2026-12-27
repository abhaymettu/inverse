"""Search and execution. Only a successful locked replay can commit."""

import json
from collections import Counter, deque
from contextlib import closing
from dataclasses import dataclass
from functools import cached_property
from heapq import heappop, heappush

from . import _pricing as pricing
from . import _store as sql
from ._conditions import fields, goal, holds, request, violations
from ._data import (
    AdapterError,
    InvalidPlan,
    Rejected,
    StalePlan,
    changed,
    digest,
    encode,
    matches,
    validate,
)
from ._guide import Guide
from ._selection import select
from ._work import Work, WorkLimit, check_advance_limit, rates


class _ReadLimit(Exception):
    """Stop searching with enough budget left for all selected replays."""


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
    fees: tuple[int, ...] = ()
    priceable: bool = True
    group: str | None = None

    @property
    def reads(self):
        # Independent replay checks the starting view and every step.
        return len(self.path) + 1

    @cached_property
    def spent(self):
        return sum(self.fees)

    @property
    def state(self):
        return self.states[-1]

    def rank(self):
        return self.cost, len(self.path), self.path


def _replay(db, app, spec, path, *, expected=None, fees=None):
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
    version = pricing.version(spec)
    steps = []
    spent = 0
    for i, key in enumerate(path):
        if key not in sql.actions(db, app):
            raise StalePlan(f"Operation {i + 1} is no longer permitted")
        fee = pricing.quote(db, app, spec, key)
        if fees is not None and fee != fees[i]:
            raise AdapterError(f"Inconsistent cost during replay of operation {i + 1}")
        if expected and version == 3 and fee != expected["steps"][i]["action_cost"]:
            raise StalePlan(f"Operation {i + 1} has a different cost")
        spent += fee
        if pricing.over_limit(spec, spent):
            raise StalePlan("Operation cost exceeds max_cost")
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
        if version == 3:
            step["action_cost"] = fee
        if expected and encode(step) != encode(expected["steps"][i]):
            raise StalePlan(f"Operation {i + 1} had different effects")
        steps.append(step)
        view, state = after, later
    if not goal(view, spec):
        raise StalePlan("Replay missed the requested output")
    effects = changed(initial, view)
    penalties = pricing.penalties(effects, spec["minimize"])
    if penalties is None:
        raise StalePlan("Cannot price a final observation")
    total = spent + sum(penalties.values())
    if pricing.over_limit(spec, total):
        raise StalePlan("Total cost exceeds max_cost")
    plan = {
        "version": version,
        "snapshot": start.id,
        "request": spec,
        "actions": [json.loads(key) for key in path],
        "steps": steps,
        "effects": effects,
        "tables": start.changes(state),
        "cost": total,
        "penalties": penalties,
        "final_state": state.id,
        "baseline_view": digest(initial),
    }
    if version == 3:
        plan["action_cost"] = spent
    if "distinct_by" in spec:
        plan["choice"] = pricing.choice(spec["distinct_by"], view, effects)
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
    if plan.get("version") not in (1, 2, 3) or digest(body) != plan.get("id"):
        raise InvalidPlan("Unrecognized or edited plan. Preview again.")
    with sql.transaction(db, write=True):
        verified = _replay(
            db, app, plan["request"], tuple(map(encode, plan["actions"])), expected=plan
        )
    receipt = {
        "status": "applied",
        "id": verified["id"],
        "effects": verified["effects"],
        "tables": verified["tables"],
        "state": verified["final_state"],
    }
    if verified["version"] == 3:
        for key in ("cost", "action_cost", "penalties", "choice"):
            if key in verified:
                receipt[key] = verified[key]
    return receipt


class _Search:
    def __init__(
        self,
        base,
        app,
        spec,
        strategy,
        baseline,
        reads,
        depth,
        budget,
        limit,
        read_cap,
        meter,
        advance_cap,
    ):
        self.base, self.app = base, app
        self.spec, self.strategy = spec, strategy
        self.baseline = baseline
        self.version = pricing.version(spec)
        self.fixed = {k: baseline[k] for k in spec["preserve"]}
        self.depth, self.budget, self.limit = depth, budget, limit
        self.guide = Guide(baseline, spec, reads)
        self.root_id = sql.State(base).id
        self.views = {self.root_id: baseline}
        # Guided root samples (including failed ones) affect later rankings.
        # A lookahead may reach their states before all samples have run.
        self.learning = strategy == "guided"
        self.read_cap = read_cap
        self.meter = meter
        self.advance_cap = advance_cap
        self.checkpoints = sql.Prefixes(base, self.root_id)
        self._cached_selection = None
        self.longest_replay = 0
        self.groups = set()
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
            "prefix_cache_hits": 0,
        }
        if self.version == 3:
            self.stats.update(
                cost_pruned=0, action_cost_calls=0, advance_quotes=0, quote_cache_hits=0
            )
        self.obstacles = Counter()
        self.queue = []
        self.seen = {}
        self.hits = {}
        self.quotes = {}
        # An exact target fixes part of the terminal penalty. Other changes
        # (even an expensive detour) may disappear before the final state.
        self.cost_floor = None
        if (
            strategy == "guided"
            and read_cap is not None
            and "action_costs" in spec
            and advance_cap != 0
        ):
            required = changed(baseline, baseline | spec["target"])
            fixed = pricing.penalties(required, spec["minimize"])
            self.cost_floor = sum((fixed or {}).values())

    def _actions(self, db):
        self.meter.charge("actions", self._selection)
        self.stats["action_lists"] += 1
        return sql.actions(db, self.app)

    def _expand(self, node, choices):
        # One heap entry per open state, carrying its remaining ranked choices.
        if not choices or not self._active(node):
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

    def _active(self, node):
        return self.seen[node.state].get(len(node.path)) is node

    def _dominates(self, a, b):
        # A suffix from identical logical state has identical future fees,
        # permissions and terminal penalties. It needs the same remaining depth.
        if len(a.path) > len(b.path) or a.spent > b.spent:
            return False
        if self.version < 3 or len(a.path) < len(b.path) or a.spent < b.spent:
            return True
        return a.path <= b.path

    def _accept(self, node, effects):
        labels = self.seen.setdefault(node.state, {})
        if any(self._dominates(old, node) for old in labels.values()):
            self.stats["duplicate_states"] += 1
            return False
        for depth, old in list(labels.items()):
            if self._dominates(node, old):
                del labels[depth]
                self.hits.pop((node.state, depth), None)
        depth = len(node.path)
        labels[depth] = node
        if goal(node.view, self.spec):
            if not node.priceable:
                self.obstacles["Cannot price a final observation"] += 1
            elif pricing.over_limit(self.spec, node.cost):
                self.obstacles["Total cost exceeds max_cost"] += 1
            else:
                self.hits[node.state, depth] = node
                node.group = node.state
                if "distinct_by" in self.spec:
                    node.group = encode(
                        pricing.choice(self.spec["distinct_by"], node.view, effects)
                    )
                self.groups.add(node.group)
                self.longest_replay = max(self.longest_replay, node.reads)
                self._cached_selection = None
        return depth < self.depth

    def _selection(self):
        # A choice remains optimal as budgets decrease until it no
        # longer fits. Search never spends its reserve. A new hit (including a
        # replacement for a dominated path) invalidates the cached selection.
        if self._cached_selection is None:
            remaining = (
                None if self.read_cap is None else self.read_cap - self.stats["search_reads"]
            )
            self._cached_selection = select(
                sorted(self.hits.values(), key=Node.rank), self.limit, remaining, self.meter
            )
        return self._cached_selection

    def _by_reads(self):
        remaining = None if self.read_cap is None else self.read_cap - self.stats["search_reads"]
        return select(sorted(self.hits.values(), key=Node.rank), self.limit, remaining)[0]

    def _priority(self):
        selected, _ = self._selection()
        # Before the first affordable hit, preserve the read-only search
        # order even if a long plan fits the reads but not the work budget.
        if not selected and self.hits and self.meter.cap is not None:
            return self._by_reads()
        return selected

    def _early_failures(self, first):
        # A missing operand might arrive in the next stage. Neither a final
        # target nor a soft penalty can rule out a repair in a later step.
        reasons = [
            f"always[{i}] failed"
            for i, clause in enumerate(self.spec.get("always", ()))
            if fields(clause) <= first.keys() and not holds(first, clause)
        ]
        for name, expected in self.fixed.items():
            if name in first and not matches(first, {name: expected}):
                reasons.append(f"Would change {name}")
        return tuple(reasons)

    def _view(self, db, state):
        # The key covers hidden state and the schema. Equal outputs, equal
        # actions or a different ordering of steps establish no equivalence.
        if state in self.views:
            self.stats["observation_cache_hits"] += 1
            return self.views[state]
        if self.read_cap is not None:
            remaining = self.read_cap - self.stats["search_reads"]
            if remaining <= 0:
                raise _ReadLimit
            # No ranking work while even the longest observed replays all fit.
            if (
                remaining <= self.longest_replay * min(self.limit, len(self.groups))
                and sum(hit.reads for hit in self._priority()) >= remaining
            ):
                raise _ReadLimit
        self.meter.charge("observe", self._selection)
        self.stats["search_reads"] += 1
        reject = None if self.learning else self._early_failures
        view, _ = sql.observe(db, self.app, reject=reject)
        if isinstance(view, sql.Skipped):
            self.stats["staged_skips"] = self.stats.get("staged_skips", 0) + 1
        self.views[state] = view
        return view

    def _restore(self, db, node):
        if self.current_path != node.path:
            checkpoint = self.checkpoints.get(node.state)
            if checkpoint is not None:
                checkpoint.backup(db)
                self.current_path = node.path
                self.stats["prefix_cache_hits"] += bool(node.path)
                return
            if self.current_path:
                self.base.backup(db)
            with sql.transaction(db, write=True):
                for previous in node.path:
                    self.meter.charge("apply", self._selection)
                    self.stats["action_executions"] += 1
                    self.stats["prefix_executions"] += 1
                    sql.perform(db, self.app, previous)
                if sql.State(db).id != node.state:
                    raise AdapterError("Prefix replay changed state. Check adapter determinism.")
            self.current_path = node.path

    def _quote(self, db, node, key):
        rules = self.spec.get("action_costs")
        if not rules:
            return 0
        if rules != "app":
            # Request rules depend only on the action, even across states.
            if key not in self.quotes:
                self.quotes[key] = pricing.quote(db, self.app, self.spec, key)
            return self.quotes[key]
        # Different depth/fee labels can reach precisely the same logical
        # state. A price belongs to that state and action, never to the view.
        pair = node.state, key
        if pair in self.quotes:
            self.stats["quote_cache_hits"] += 1
            return self.quotes[pair]
        self.meter.charge("action_cost", self._selection)
        self.stats["action_cost_calls"] += 1
        self.quotes[pair] = pricing.quote(db, self.app, self.spec, key)
        return self.quotes[pair]

    def _try(self, db, node, key):
        self._restore(db, node)
        self.stats["evaluations"] += 1
        with sql.transaction(db):
            fee = self._quote(db, node, key)
            spent = node.spent + fee
            # Only paid operation charges are irreversible. A subsequent
            # operation can reduce or entirely repair a terminal penalty.
            if pricing.over_limit(self.spec, spent):
                self.stats["cost_pruned"] += 1
                self.obstacles["Operation cost exceeds max_cost"] += 1
                return None
            self.meter.charge("apply", self._selection)
            self.stats["action_executions"] += 1
            try:
                trace = sql.perform(db, self.app, key)
            except Rejected as exc:
                self.stats["rejected"] += 1
                self.obstacles[str(exc) or "Application rejected an action"] += 1
                return None
            state = sql.State(db).id
            view = self._view(db, state)
            if isinstance(view, sql.Skipped):
                self.stats["preservation_failures"] += 1
                self.obstacles.update(view.reasons)
                return None
            effects = changed(self.baseline, view)
            failed = violations(view, self.spec)
            violated = bool(failed) or not matches(view, self.fixed)
            if not node.path and self.strategy == "guided":
                self.guide.learn(key, effects, trace, violated, fee)
            if violated:
                self.stats["preservation_failures"] += 1
                for i in failed:
                    self.obstacles[f"always[{i}] failed"] += 1
                for name in self.fixed.keys() & effects.keys():
                    self.obstacles[f"Would change {name}"] += 1
                return None
            penalties = pricing.penalties(effects, self.spec["minimize"])
            child = Node(
                node.path + (key,),
                node.states + (state,),
                view,
                spent + sum((penalties or {}).values()),
                trace.writes,
                node.fees + (fee,),
                penalties is not None,
            )
            if self._accept(child, effects):
                choices = self._actions(db)
                if choices and self.stats["evaluations"] < self.budget:
                    self.checkpoints.keep(db, node.state, state)
                return child, choices
        return None

    def _seek_cheaper(self, singles=0):
        if self.cost_floor is None or not self.hits or self.stats["evaluations"] >= self.budget:
            return False
        if singles:
            # Finish learning single actions if we can also afford all their replays.
            slots = min(self.limit, len(self.groups) + singles)
            if self.read_cap - self.stats["search_reads"] >= singles + 2 * slots:
                return False
        chosen = self._priority()
        return bool(chosen) and chosen[0].cost > self.cost_floor

    def _improve(self, work, pending):
        """One bounded pass over cheaper routes. Return every untried edge."""
        floor, self.cost_floor = self.cost_floor, None
        allowance = min(self.read_cap, self.budget - self.stats["evaluations"])
        if self.advance_cap is not None:
            allowance = min(allowance, self.advance_cap)
        opened = []
        heap = []

        def offer(node, keys):
            if keys and self._active(node):
                rest = dict.fromkeys(keys)
                opened.append((node, rest))
                # Price a parent lazily. Its outgoing fees cannot be negative.
                heappush(heap, (node.spent, len(node.path), 0, (), node.path, "", node, rest))

        for node, keys in pending:
            offer(node, keys)
        blocked = False
        while heap and self.stats["evaluations"] < self.budget:
            charge, depth, priced, _, _, key, node, rest = heappop(heap)
            # The first witness stays affordable. _view protects its reads,
            # and a dominating replacement needs at most as many reads.
            first = self._priority()[0]
            if charge + floor >= first.cost:
                break
            if not self._active(node) or depth + 2 > self.read_cap - self.stats["search_reads"]:
                continue
            if not priced:
                if blocked or not allowance:
                    continue
                if self.spec["action_costs"] == "app":
                    self._restore(work, node)
                with sql.transaction(work):
                    for key in rest:
                        sample = self.guide.samples.get(key)
                        if sample and sample.violated:
                            continue
                        try:
                            fee = self._quote(work, node, key)
                        except WorkLimit:
                            # A quote can cost more than executing and reading
                            # an already priced edge. Finish the paid work first.
                            allowance = 0
                            break
                        self.stats["advance_quotes"] += 1
                        total = node.spent + fee
                        if total + floor < first.cost:
                            score = self.guide.score(node, key) if depth else ()
                            heappush(heap, (total, depth, 1, score, node.path, key, node, rest))
                        allowance -= 1
                        if not allowance:
                            break
                continue
            del rest[key]
            try:
                child = self._try(work, node, key)
            except _ReadLimit:
                # Another priced edge might reach a known state for a lower fee.
                # Never claim exhaustion after skipping even one unseen state.
                blocked = True
                continue
            if child:
                offer(*child)
        if blocked:
            raise _ReadLimit
        return [(node, keys) for node, keys in opened if self._active(node)]

    def run(self):
        failed = violations(self.baseline, self.spec)
        if failed:
            for i in failed:
                self.obstacles[f"Initial always[{i}] failed"] += 1
            return self._result(True)
        with closing(self.checkpoints), sql.snapshot(self.base) as work:
            try:
                return self._search(work)
            except _ReadLimit:
                return self._result(False, "observations")
            except WorkLimit:
                return self._result(False, "work")

    def _search(self, work):
        root = Node((), (self.root_id,), self.baseline, 0, set())
        if self._accept(root, {}):
            choices = deque(self._actions(self.base))
            # With no lookahead and no room past the initial menu, no
            # continuation can use a checkpoint, even after a refusal.
            if self.cost_floor is None and len(choices) >= self.budget:
                self.checkpoints.max_entries = 0
            pending = []
            while choices:
                if self.stats["evaluations"] == self.budget:
                    return self._result(False)
                if self._seek_cheaper(len(choices)):
                    pending = self._improve(work, [(root, choices), *pending])
                    # The zero-length label is always active, even after a cycle.
                    choices = deque(pending.pop(0)[1])
                    continue
                child = self._try(work, root, choices.popleft())
                if child:
                    pending.append(child)
            self.learning = False
            pending = [(n, keys) for n, keys in pending if self._active(n)]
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
            if self._seek_cheaper():
                pending = [
                    (node, [key, *(k for _, k in rest)]) for _, _, key, node, rest in self.queue
                ]
                self.queue.clear()
                for node, keys in self._improve(work, pending):
                    self._expand(node, keys)
                pending.clear()
                continue
            _, _, key, node, rest = heappop(self.queue)
            if not self._active(node):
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
        selected, complete = self._selection()
        if self.read_cap is not None:
            remaining = self.read_cap - self.stats["search_reads"]
            if sum(hit.reads for hit in selected) > remaining:
                raise RuntimeError("Replay selection exceeds the observation budget")
        if not complete:
            exhaustive = False
            if stop != "work":
                stop = "observations" if self._by_reads() == selected else "work"
        replay_work = self.meter.replay(selected)
        total_work = self.meter.used + replay_work
        if self.meter.cap is not None and total_work > self.meter.cap:
            raise RuntimeError("Replay selection exceeds the work budget")
        for hit in selected:
            count = len(hit.path)
            with sql.snapshot(self.base) as db, sql.transaction(db):
                plan = _replay(db, self.app, self.spec, hit.path, fees=hit.fees)
            if self.spec.get("action_costs") == "app":
                self.stats["action_cost_calls"] += count
            if plan["cost"] != hit.cost:
                raise AdapterError("Inconsistent total during replay")
            self.stats["action_executions"] += count
            self.stats["replay_executions"] += count
            self.stats["action_lists"] += count
            self.stats["replay_reads"] += hit.reads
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
                "max_work": self.meter.cap,
                "max_advance_quotes": self.advance_cap,
                "work_costs": self.meter.costs,
                "limit": self.limit,
                "strategy": self.strategy,
            },
            "baseline": self.baseline,
            "request": self.spec,
            "stats": self.stats
            | {
                "search_work": self.meter.used,
                "replay_work": replay_work,
                "work": total_work,
                "output_reads": self.stats["search_reads"] + self.stats["replay_reads"],
                "states": len(self.seen),
                "solutions": len({n.state for n in self.hits.values()}),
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
    action_costs=None,
    max_cost=None,
    distinct_by=None,
    max_steps=3,
    max_evaluations=1000,
    max_observations=None,
    max_work=None,
    max_advance_quotes=None,
    work_costs=None,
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
    check_advance_limit(max_advance_quotes)
    costs = rates(max_work, work_costs)
    with sql.snapshot(db) as base:
        baseline, reads = sql.observe(base, app)
        spec = request(baseline, target, preserve, minimize, where, always)
        pricing.prepare(spec, baseline, app, action_costs, max_cost, distinct_by)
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
            Work(max_work, costs, action_costs == "app"),
            max_advance_quotes,
        ).run()
