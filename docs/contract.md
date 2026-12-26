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

## Request and ranking

`preview(db, app, *, target, preserve=(), minimize=None, max_steps=3, max_evaluations=1000, limit=3, strategy="guided")` returns a JSON-compatible dictionary.

- `target` is a nonempty map of names to final values. Names in the request must exist initially. JSON comparison ignores object key order and distinguishes missing values, null, booleans, integers and floats. Use integer minor units for money.
- `preserve` names must equal the original values after **every** operation. Temporary damage followed by repair is ineligible. Preconditions inside a single operation remain the application's responsibility.
- `minimize` maps names to nonnegative integer penalties. Add a penalty once per changed name in the final view. A nested value counts as one observation. Split it into named fields for finer control. Unlisted names cost zero. Omitting the map prices every original non-target name at one. An empty map gives all states zero cost.
- Rank by final cost and then by number of operations. Return up to `limit` distinct final database states, one path per state. Ties are deterministic. Different sequences with the same final state share a result. An already satisfied goal admits an empty path.
- The budget counts attempted search edges, including refusals, preservation failures and revisits. Prefix reconstruction and final verification use extra work. `stats.action_executions` includes both, with `prefix_executions` and `replay_executions` broken out. `stats.output_reads` counts all observer calls and `action_lists` counts permission enumerations. The budget places no direct limit on SQL statements, rows read, memory, or elapsed time. The session tool caps the requested search parameters at host-provided values.

## How search works

The planner takes a private SQLite backup and measures single actions against it. A second working copy caches one prefix. Each candidate extension runs in a transaction that always rolls back. Changing prefixes restores the frozen source and reapplies the known path. A failed write cannot affect the next candidate.

Guided search estimates remaining numeric and ISO date differences by composing measured changes. Other JSON outputs use equality. Column reads and writes from SQLite, including trigger bodies, suggest action dependencies even when neither action individually affects a goal. New permissions, possible overwrites of the same priced field, and observed preservation failures influence priority. When all remaining two-step candidates fit the budget, search groups them by prefix to reduce work. These traces can include potential reads or writes that never affected a row. They guide ordering only. A choice that appears useless, harmful, redundant or noncommuting is still eligible for replay. Use `strategy="breadth"` for a deterministic breadth-first comparison. Both strategies can spend the full budget.

After a step, a logical fingerprint covers schema definitions, rows, row identities, user version, application ID and SQLite sequences. Hidden state matters even when observations agree. A previously reached identical state at an equal or smaller depth needs no second expansion. A shorter path reopens the state. This works because permissions and future behavior depend only on state, preserved invariants hold along every surviving path, and ranking uses terminal changes and path length. Budget termination remains inconclusive unless all eligible continuations have been considered. Full exhaustion establishes the best costs only within the given depth and operation set.

Both search and replay scan logical tables, and the frontier stores remaining operation choices. Large databases, huge action spaces and long horizons can be expensive. The guidance makes no universal speed guarantee. The tests include canceling pairs, purely three-way effects, counterproductive first steps and a hidden SQL dependency.

## Preview evidence and transaction boundary

Every returned plan gets a separate full replay from the same untouched snapshot. The engine re-enumerates permitted operations and checks constraints at every step. Each plan includes the ordered actions, initial and final fingerprints, request, observed before/after changes, per-step changes, cost contributions and changed-row counts by table. Row counts are net differences keyed by rowid or the primary key for WITHOUT ROWID tables. A key change can appear as deletion plus insertion. A restored value can disappear from the net result and still appear in step evidence. Values the app never exposes are visible only through fingerprints and table summaries.

`inverse.apply(db, app, plan)` takes a write lock with `BEGIN IMMEDIATE` before comparing state. It rejects changed contents, observations, permissions or replay effects. Each step must reproduce the selected fingerprints and observed changes. Only a matching final replay commits. A failed apply rolls back the whole transaction, including trigger writes. A concurrent writer may produce SQLite's lock error. No undo after a successful commit is provided. Returning to the same logical contents is considered the same state.

Catch `inverse.StalePlan` and preview again after changes. `inverse.InvalidPlan` covers edited or unrecognized plans. Plan IDs detect accidental edits. They provide no authentication. Keep Python and CLI inputs trusted. Use one `inverse.Agent` session per caller to hold pending plans on the host, with application authorization enforced by that host. Never register arbitrary client-supplied code or database paths.
