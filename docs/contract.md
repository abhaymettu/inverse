# Forward adapter and execution contract

## Integrating a local application

Pass an object or module with these functions. The engine supplies a standard `sqlite3.Connection` for each call. A caller supplies the target separately.

| Function | Responsibility |
| --- | --- |
| `observe(db)` | Return a dictionary of stable observation names to finite JSON values. Include every value a caller may want to preserve, price or explain. |
| `actions(db)` | Yield a finite, complete set of permitted operations in the current state. Each operation is a nonempty JSON object. Permissions and parameter choices may change after a step. |
| `apply(db, action)` | Execute the ordinary operation and its normal transactional side effects. Raise `inverse.Rejected(reason)` for an expected business refusal. Other exceptions stop the search or abort application. |

For example, a store selling fixed-size cases could expose its existing stock count this way.

```python
class Stock:
    @staticmethod
    def observe(db):
        n, size = db.execute("SELECT cases, units FROM stock").fetchone()
        return {"available_units": n * size, "case_size": size}

    @staticmethod
    def actions(db):
        yield {"op": "receive"}
        if db.execute("SELECT cases FROM stock").fetchone()[0] > 0:
            yield {"op": "dispatch"}

    @staticmethod
    def apply(db, action):
        step = {"receive": 1, "dispatch": -1}[action["op"]]
        db.execute("UPDATE stock SET cases=cases+?", (step,))
```

```python
import sqlite3
import inverse

db = sqlite3.connect(":memory:")
db.executescript("CREATE TABLE stock(cases, units); INSERT INTO stock VALUES (3, 8);")
report = inverse.preview(db, Stock, target={"available_units": 40},
                         preserve=["case_size"], max_steps=2)
assert report["plans"][0]["actions"] == [{"op": "receive"}] * 2
assert Stock.observe(db)["available_units"] == 24
db.close()
```

The integrator chooses the vocabulary, finite domains, exposed effects and real permission checks. No dependency graph, effect formula, undo operation, target-specific action list or inverse is required. To bind a custom CLI, call `inverse.cli.main({"inventory": Stock})` in your entry point. Only apps with a `seed(db)` function get an init command.

## Required execution model

- Use trusted, deterministic in-process Python and a dedicated idle connection to one small SQLite database. Use standard tuple or `sqlite3.Row` results, standard text conversion, ordinary tables with stable keys, deterministic queries and SQLite defaults. SQLite foreign keys are enabled during operations. Each completed step must leave them valid.
- Information needed to decide legality, outputs and effects must be a function of the logical database contents and fixed app code. Use explicit ordering. Include time, random choices and any permission data as rows if they influence behavior. Handle expected failures explicitly. An unbounded generator or a long-running SQL query can overrun the caller's wall-clock budget.
- Keep observation and action enumeration read-only. Use only DML and reads through the supplied connection for operations. Avoid transaction control, connection settings, persistent cursors, temporary or attached databases, virtual tables, external services, connection-local state, custom functions, and side effects outside SQLite.
- Isolation protects transactional database changes. An in-process adapter can still do arbitrary work. The SQL authorizer catches ordinary mistakes such as a commit, schema alteration or write from an observer. It is not a security sandbox. Give the engine a connection without a custom authorizer. Use disposable local data.

## Deferring an expensive calculation

An adapter can return `inverse.staged(first, finish)` from `observe`. For example, count packs now and calculate the invoice only if needed. See the [complete Oscar adapter](../examples/workshop/adapter.py).

```python
def observe(db):
    counts = read_pack_counts(db)

    def finish():
        return {"total": invoice_in_pence(db)}

    return inverse.staged(counts, finish)
```

Both parts must produce disjoint dictionaries. Together they must give the same stable view as an ordinary observation. The engine can call `finish()` once, synchronously, under the same read-only guard. It must work on every supported state, including rejected ones. Keep checks that must run on every read in the first part.

Only a broken `preserve` field or an `always` clause with **all** operands present can stop a read early. A final target, temporary cost or partial sum cannot. The starting view, guided search's initial learning phase, fresh verification and explicit application always use full views. If most failures happen during learning, deferring work may save nothing.

An early stop still costs one observation and its full work charge. `stats.get("staged_skips", 0)` counts omitted calls to `finish`. The search can reuse the rejection for an identical logical state. `obstacles` counts only failures it measured. For example, an order rejected for too few pens may also lose free shipping, but the engine can skip the shipping calculation. Return an ordinary dictionary when you need all of those diagnostics.

## Request and ranking

```python
preview(db, app, *, target=None, where=(), always=(), preserve=(), minimize=None,
        action_costs=None, max_cost=None, distinct_by=None,
        max_steps=3, max_evaluations=1000, max_observations=None,
        max_work=None, max_advance_quotes=None, work_costs=None, limit=3,
        strategy="guided")
```

Supply a nonempty `target` object, final `where` clauses or both. Every condition must pass. The result is a JSON-compatible dictionary. All named observations must exist initially.

| Parameter | When checked | Meaning |
| --- | --- | --- |
| `target` | Final state | Match each specified observation to its exact JSON value. |
| `where` | Final state | Satisfy each comparison, including both ends of a range. |
| `preserve` | After each operation | Keep each listed observation equal to its initial value. |
| `always` | Initial state and after each operation | Satisfy every comparison even if later operations could repair a violation. |

An initial `always` violation rules out every path, including an empty path. Rules inside a single operation remain the application's responsibility.

### Comparisons

Each item in `where` or `always` has exactly three keys. Choose one left operand (`field` or `terms`), an `op` and one right operand (`value` or `other`). The following final request sets an inclusive range, compares two readings and limits the difference between them.

```json
{
  "where": [
    {"field": "output", "op": ">=", "value": 10},
    {"field": "output", "op": "<=", "value": 15},
    {"field": "output", "op": "<=", "other": "capacity"},
    {"terms": {"capacity": 1, "output": -1}, "op": "<=", "value": 2}
  ]
}
```

- `field` and `other` are exact observation names. A dot has no special meaning. `value` is a literal. The engine accepts no SQL or code expressions.
- With a direct field, `==` and `!=` use the same JSON comparison as `target`. Object key order is immaterial. Null, booleans, integers and floats are distinct. A missing field fails even `!=`.
- Ordered comparisons (`<`, `<=`, `>`, `>=`) require either two finite numbers or two dates in canonical `YYYY-MM-DD` form. Booleans are excluded.
- `terms` is a nonempty map from observation names to numeric coefficients. All values on both sides must be numbers. All six operators compare the resulting sum numerically. Numeric ordering and arithmetic use exact fractions of the decimal strings of the supplied Python numbers. A float may have lost precision before reaching the planner. Prefer integer minor units.
- Invalid initial operand types or unknown names raise `ValueError`. A field that later disappears or no longer supports the comparison fails that condition.

### Cost model

A plan's `cost` is the sum of its terminal `penalties` and its accumulated `action_cost`. All charges are nonnegative integer points. The optional `max_cost` ceiling is inclusive. The application uses the request in the selected plan, including its original rates. Preview again to change those rates.

`minimize` prices differences between the initial and final views. It accepts either form for each name.

| Entry | Charge |
| --- | --- |
| `"owner": 5` | Five points once if the final JSON value differs, including disappearance. Nested values count as one observation. |
| `"hours": {"per_unit": 3}` | Three points per unit of absolute change. Moving from 10 to 8 or 12 costs six points. |
| `"start": {"per_unit": 2}` | Two points per calendar day of absolute difference between canonical `YYYY-MM-DD` dates. |

Flat weights may be zero. Per-unit rates are positive integers. Numeric changes use the same decimal fractions as comparisons. Each product rounds **up** to a whole point, so changing by 0.15 at a rate of 10 costs two points. Choose a larger scale to preserve finer distinctions. A missing or incompatible quantity makes an endpoint ineligible. Intermediate quantities can be restored. Use `always` or `preserve` for constraints throughout a plan.

An explicit map leaves unlisted names unpriced. `minimize={}` counts only operation fees. If omitted, each initial observation costs one except exact target names and direct left-hand `field` names in `where`. Names used only in `terms` or `other` keep the default penalty.

`action_costs` is optional. The default charges zero per operation. A rule list works without changing the adapter.

```json
{
  "action_costs": [
    {"match": {}, "cost": 1},
    {"match": {"op": "assign", "task": "audit"}, "cost": 3}
  ],
  "max_cost": 12
}
```

Every matching rule adds its fee on every use. Each named top-level action key must match its JSON value exactly. The empty match covers all operations. Here assigning the audit task costs four points, all other operations cost one. Fees remain charged even if a later action undoes the change.

If fees depend on current state, pass `action_costs="app"` and implement the optional `app.action_cost(db, action)`. It must return a nonnegative integer from the **pre-operation** state for any enumerated action, even one the application might refuse. Use a deterministic, read-only lookup on the supplied connection. Keep price inputs in ordinary tables. Keep the lookup independent of `observe`. During search the first quote for an operation in a particular logical state can serve every route to that state. Each step of verification and explicit apply obtains a fresh quote. A changed quote invalidates a plan even if a later decrease would restore the same total. The adapter must still enforce any real spending or permission rules itself.

### Choices and limits

Rank by total cost and then by number of operations. Return up to `limit` distinct final database states, one path per state. An already satisfied goal admits an empty path. For requests with new pricing or grouping options, break ties lexicographically by the sequence of canonical JSON action strings.

Use `distinct_by` to collapse similar results before spending the verification budget. A verified plan includes its group in `choice`. When verification is unrestricted the best-ranked path for each group wins.

| `distinct_by` | One result per |
| --- | --- |
| Omitted | Complete logical database state, including hidden records |
| `["owner", "shift"]` | Combination of the named final values, distinguishing missing keys from nulls |
| `"view"` | Entire final observation dictionary |
| `"changes"` | Sorted set of changed observation names, ignoring their new values |

Grouping affects selection only. Search still explores different states with identical observations, including their different permissions. `stats.solutions` counts eligible distinct states before grouping. The `frontier` shows the lowest observed cost at each depth that improves upon shorter paths, including cheaper routes to an identical end state. It can include candidates beyond `limit` or outside the remaining replay budget. Only `plans` have passed independent replay. Use a smaller `max_steps` to request the shorter alternative explicitly.

| Limit | What it counts |
| --- | --- |
| `max_steps` | Operations per plan. Zero checks only the initial state. |
| `max_evaluations` | Attempted search edges, including refusals, unaffordable operations, preservation failures and revisits. Prefix reconstruction and final verification add extra operations. |
| `max_observations` | Optional positive cap on actual calls to `observe` during preview, including baseline and independent verification. Apply runs separately. |
| `max_advance_quotes` | Optional nonnegative ceiling on prices checked ahead of execution. Zero disables the extra comparison. |
| `max_work` | Optional integer ceiling on weighted adapter calls in one preview. Must cover at least the baseline reading. |

### Sharing the observation budget

A verified path of length *d* needs *d* + 1 fresh replay reads on top of search reads. This includes one fresh read even for a zero-step plan. Each returned plan has its own replay from the original snapshot.

Search reserves nothing for hypothetical solutions. As eligible paths arrive, the engine assigns the remaining reads to a set of observed choices in this order.

1. Keep the highest-ranked path that can still be verified. This single path takes priority even if several more expensive paths would fit instead.
2. Fit the greatest possible number of additional groups up to `limit`.
3. Among equally large sets with that first path, prefer the best second path, then the best third path, and so on, using the normal cost, length and tie order.

The shortest replay in each remaining group determines how many groups can fit. The engine then scans candidates in rank order, accepting a longer route only if enough reads remain for the other groups. For example, with six reads left, a two-read first choice leaves four. A three-read second choice would crowd out a two-read third choice. If the second group also has a two-read route, all three can be verified. The shorter route can cost more in application terms.

Search uses spare reads to look for improvements. A new hit can change the set, including replacing several choices with a better first path. The rule optimizes over observed candidates at that moment. Holding reads for alternatives may leave a cheaper or shorter path undiscovered. Request `limit=1` to give exploration priority over extra choices. Increasing the budget can change which choices appear.

An edge to a cached state, an unaffordable fee or a refusal can be processed without a new reading. An edge needing a reserved or unavailable read stops ordinary search. During the price comparison below, already quoted edges can still reach a cached state for less. The reported `evaluations` count includes each attempted edge, including any blocked by the read cap. Even one blocked edge prevents a claim of exhaustion. A cap can also prevent verification of the preferred list even when every edge was searched. With only a read cap, both cases produce `exhaustive=false` and `stop="observations"`. The same applies if a shorter fallback fills the last slot. `stop="budget"` means the edge budget stopped search. `stop="exhausted"` requires completion of search and verification of the preferred list up to `limit`. An incomplete result is `found` if any plan was verified and `unknown` otherwise.

`stats.output_reads` equals `search_reads` (including baseline) plus `replay_reads`. `observation_cache_hits` counts reused readings. `action_executions` includes all attempted actions with `prefix_executions` and `replay_executions` broken out. `action_lists` counts permission enumerations. For version 3 requests, `cost_pruned` counts operations skipped before execution because their fee alone would take accumulated charges over the ceiling. `action_cost_calls` counts every call to the optional adapter lookup during search and verification, including unused advance quotes. The session tool caps search budgets at host-provided values. These budgets impose no direct limits on SQL statements, rows read, memory or elapsed time.

### Sharing a work budget

`work_costs` maps callback names to positive integer units. Omitted rates are one. The budget is optional and separate from the price of a plan. The host can fix both rates and a maximum in `Agent(db, app, max_work=..., work_costs=...)`. A tool caller can lower the ceiling. Only the host sets rates.

| Callback | Charged for |
| --- | --- |
| `observe` | The initial view, each uncached search reading and every fresh verification reading |
| `actions` | Each enumeration of permissions regardless of the number of operations yielded |
| `apply` | Each attempted operation, including refusals, interrupted branches, prefix reconstruction and replay |
| `action_cost` | Each actual app quote, including speculative lookups and verification. Rule lists use no app calls. |

A plan of length *d* needs one initial reading and *d* complete verification steps. Each step takes one reading, one permission list, one operation and, with `action_costs="app"`, one price lookup. For example, at rates `{"observe": 2, "actions": 3, "apply": 7, "action_cost": 19}`, one dynamically priced step uses 31 units. Verifying a two-step plan uses 64, including the fresh starting view. A separate apply is outside the preview budget.

Before making another call, search protects the full verification bill for the selected choices. The same first-plan and group preferences described above apply under **both** limits. For a fixed number of choices the starting cost is fixed and each extra operation adds the same amount to both budgets. Shortest routes therefore determine how many groups fit. The selection may change as better candidates arrive. In particular, reserving a long plan can stop discovery of a cheaper short route. Before any plan fits both limits, the original read budget still guides search order and can reserve readings for a route that is too expensive to verify.

`stats.work` is the sum of `search_work` and `replay_work`. For a direct cross-check, multiply `output_reads`, `action_lists`, `action_executions` and `action_cost_calls` (zero if omitted) by their respective rates in `bounds.work_costs` and add them. These counts include verification. `stop="work"` indicates that the work limit stopped a required call or prevented verification of the preferred list. The result remains partial. The limit counts callback invocations only. It does not cap the work inside one call, copying, table scans, memory or elapsed time.

## How search works

The planner takes a private SQLite backup and measures single actions against it. A second working copy holds the current prefix. A successful branch with further choices may be committed on that private copy, saved in memory and immediately replaced by its parent. Failed operations roll back. Checkpoints use SQLite backup and are scoped to one preview. The cache retains up to 16 databases and 8 MiB of database pages in total, plus SQLite overhead. Switching to a cached state saves all the prefix operations. Otherwise the planner restores the frozen source and reapplies the path. `stats.prefix_cache_hits` counts non-root restores from checkpoints, and `prefix_executions` counts individual operations actually rerun.

Checkpoints trade copying and memory for fewer calls to the app. Very wide menus can evict states before reuse. They can also finish without revisiting any state. Time these workloads with your own data. Verification always starts again from the untouched source.

Guided search estimates remaining numeric and ISO date differences by composing measured changes on both sides of each comparison. Other JSON outputs use equality. Column reads and writes from SQLite, including trigger bodies, suggest action dependencies even when neither action individually affects a goal. New permissions, possible overwrites of the same priced field, and observed preservation failures influence priority. When all remaining two-step candidates fit the budget, search groups them by prefix to reduce work. These traces can include potential reads or writes that never affected a row. They guide ordering only. A choice that appears useless, harmful, redundant or noncommuting is still eligible for replay. Use `strategy="breadth"` for a deterministic breadth-first comparison. Both strategies can spend the full budget.

### Looking for cheaper routes under a read cap

With both `action_costs` and `max_observations`, guided search can make one extra comparison of open routes. It keeps the ordinary order until an eligible goal fits the verification read budget. If the remaining single operations and their possible replays up to `limit` all fit, it finishes measuring them first. The engine skips the comparison when the first plan already costs only the penalties forced by exact `target` values.

The comparison considers accumulated operation fees plus those unavoidable penalties. Each fee comes from the actual parent state. An operation that previously broke a preservation condition stays in ordinary search. Among candidates that could strictly improve the first cost, smaller cumulative fees go first, then shorter paths, then guidance and deterministic action order. A promising detour may temporarily carry a large penalty. Only the final view determines that charge. The comparison leaves all untried operations available for ordinary search if budget remains.

`stats.advance_quotes` counts prices obtained ahead of execution, including rule-based prices. At most the smaller of `max_observations` and the remaining `max_evaluations` at the start of the comparison can be requested in advance. `max_advance_quotes` can lower that ceiling in a preview or agent session. Zero keeps the original guided order, charging prices only when trying an operation. It may allow more choices when lookups are expensive, or miss a better path when observations are scarce. The limit counts advance checks even if cached. It does not cap prices needed for ordinary attempts or fresh replay. For app prices, search reuses a quote only for the same operation and full logical pre-operation state. Different routes can reach that state. Identical visible outputs alone are insufficient. `stats.quote_cache_hits` includes use of an advance quote when trying the operation. A check in advance may itself hit this cache. If another lookup would overspend the work budget, an already priced operation may still fit. Rule-based fees depend only on the operation. Verification and apply price each step again. Dynamic prices can cost extra prefix executions and SQL calls.

The change of order keeps an affordable witness available. A new read cannot spend its replay budget, and a dominating path to the same state requires at most as many reads. It does not guarantee a lower final cost or more choices than another search order. For example, with five reads and a first one-step hit, only one more unseen outcome can be tested before replay. A cheaper action might fail while the next one would have worked.

### State identity and search bounds

After a step, a logical fingerprint covers schema definitions, rows, row identities, user version, application ID and SQLite sequences. Hidden state matters even when observations agree. Within one search the engine stores one view per logical fingerprint, including states that fail a preservation check. It never infers that two operations commute. A ledger, trigger or hidden permission change makes a different state even when the view is unchanged. New previews, verification and apply always read afresh.

For an identical logical state, search keeps each route that trades fewer steps for higher accumulated fees. A route using no more steps and no more fees can take the same suffix, with the same permissions, future charges and terminal changes. It can therefore replace the other route. Zero-fee cycles lose on length. With tied costs and lengths the deterministic tie rule selects a single prefix. This reasoning requires all inputs to future behavior to be captured in logical state. For example, put any applicable history of prior discounts in a table.

Only irreversible operation charges can rule out a prefix on cost alone. A temporarily expensive change to an observation can be undone later. Budget termination remains inconclusive unless all eligible continuations have been considered. Full exhaustion establishes the best costs only within the given depth and operation set.

Both search and replay scan logical tables. Memory grows with cached views, surviving routes and remaining operation choices. Large databases, huge action spaces and long horizons can be expensive. The guidance makes no universal speed guarantee. The tests include canceling pairs, purely three-way effects, counterproductive first steps and a hidden SQL dependency.

## Preview evidence and transaction boundary

Every returned plan gets a separate full replay from the same untouched snapshot. The engine re-enumerates permitted operations, checks constraints and compares step fingerprints and observed changes with search. Existing exact requests retain version 1 plans and comparison requests retain version 2. A per-unit rate, operation fees, a ceiling or explicit grouping selects version 3. The current package accepts all three. Version 3 reports each step’s fee and the total operation charge. Its apply receipt includes the verified cost breakdown. Each plan includes the ordered actions, initial and final fingerprints, request, observed before/after changes, per-step changes, cost contributions and changed-row counts by table. Row counts are net differences keyed by rowid or the primary key for WITHOUT ROWID tables. A key change can appear as deletion plus insertion. A restored value can disappear from the net result and still appear in step evidence. Values the app never exposes are visible only through fingerprints and table summaries.

`inverse.apply(db, app, plan)` takes a write lock with `BEGIN IMMEDIATE` before comparing state. It rejects changed contents, observations, permissions or replay effects. Each step must reproduce the selected fingerprints and observed changes. Only a matching final replay commits. A failed apply rolls back the whole transaction, including trigger writes. A concurrent writer may produce SQLite's lock error. No undo after a successful commit is provided. Returning to the same logical contents is considered the same state.

Catch `inverse.StalePlan` and preview again after changes. `inverse.InvalidPlan` covers edited or unrecognized plans. Plan IDs detect accidental edits. They provide no authentication. Keep Python and CLI inputs trusted. Use one `inverse.Agent` session per caller to hold pending plans on the host, with application authorization enforced by that host. Never register arbitrary client-supplied code or database paths.
