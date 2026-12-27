<a name="working-with-inverse"></a>

# Working with Carom

Ask a local application for a different calculated result. Carom tries permitted operations on private SQLite copies, ranks the alternatives, and shows what each one changed. Choosing a plan runs those same operations in one checked transaction.

The application provides three forward functions. It can calculate its outputs in Python, SQL, or both. The scheduler and shopping basket below use the same planner.

## Try it

Python 3.11+ and SQLite 3.37+ are required. The package has no runtime dependencies outside the standard library. From the repository root, install with `python -m pip install .` in a virtual environment. Use disposable local databases.

```python
import sqlite3
from datetime import date, timedelta

import inverse
from inverse.examples import schedule

db = sqlite3.connect(":memory:")
schedule.seed(db)
before = schedule.observe(db)
earlier = date.fromisoformat(before["project_end"]) - timedelta(weeks=2)
weights = {k: 1 for k in before if k.startswith("owner.")}
weights["owner.ingest"] = 5

result = inverse.preview(
    db, schedule,
    target={"project_end": str(earlier)},
    preserve=["team", "estimates", "leave", "other_commitments"],
    minimize=weights, max_steps=2, limit=4,
)
print(before["project_end"], earlier, result["exhaustive"])
for plan in result["plans"]:
    print(plan["cost"], plan["actions"])
```

The forecast moves from **March 5 to February 19, 2027**. Four distinct assignments work within two operations. Changing the owner of ingest carries a penalty of five. Each other handoff costs one.

| Cost | First handoff | Second handoff |
| ---: | --- | --- |
| 2 | Audit to Bo | Export to Dia |
| 6 | Audit to Bo | Ingest to Dia |
| 6 | Ingest to Dia | Transform to Bo |
| 6 | Ingest to Dia | Transform to Chen |

The original database still forecasts March 5. Inspect `plan["effects"]`, `plan["steps"]` and `plan["tables"]` before choosing. To select the first alternative in this disposable example, explicitly run the following.

```python
chosen = result["plans"][0]
receipt = inverse.apply(db, schedule, chosen)
print(receipt["effects"]["project_end"])
# {'before': '2027-03-05', 'after': '2027-02-19'}
db.close()
```

## Use the CLI

Run in the checkout with fresh filenames. Each request is a JSON object on standard input. The CLI refuses to initialize an existing file.

```sh
inverse init schedule project.sqlite
inverse preview schedule project.sqlite < examples/schedule.json > choices.json
python -c 'import json; [print(p["id"], p["actions"], p["effects"]) for p in json.load(open("choices.json"))["plans"]]'
```

After reviewing a plan, set `PLAN_ID` to its full ID. Keep the preview file under your control.

```sh
inverse apply schedule project.sqlite --choose "$PLAN_ID" < choices.json
inverse observe schedule project.sqlite
```

For a different problem, try a basket with inventory reservations, tax and a shipping threshold.

```sh
inverse init shop basket.sqlite
inverse preview shop basket.sqlite < examples/shop.json
```

The original total is **$59.60**. Adding a pack of clips or two fuses brings it down to **$55.00** by unlocking free shipping. The first fuse alone raises the total to $61.80. The request prices a change to the fuse line below a change to the clips line, so two additions win. Both preserve the original lamp and cable quantities, shipping service and arrival time. The replay also reports the stock and ledger changes made by a SQL trigger.

## Price the plan and compare alternatives

The cheapest plan depends on what the extra work costs. Suppose each addition adds three handling points. Keep the same penalties for changing basket lines and set a ceiling of seven points.

```python
import sqlite3
import inverse
from inverse.examples import shop

db = sqlite3.connect(":memory:")
shop.seed(db)
options = inverse.preview(
    db, shop, target={"total_cents": 5500},
    preserve=["units.lamp", "units.cable", "service", "days_to_arrival"],
    minimize={"units.clips": 3, "units.fuse": 1, "units.bulb": 2},
    action_costs=[{"match": {"op": "add"}, "cost": 3}],
    max_cost=7, distinct_by=["units.clips", "units.fuse"], max_steps=2,
)
for plan in options["plans"]:
    print(plan["cost"], plan["choice"])
# 6 {'units.clips': 1, 'units.fuse': 0}
# 7 {'units.clips': 0, 'units.fuse': 2}
db.close()
```

Clips now win. One change to the clips line costs three points, plus three for handling. The fuse line costs one point, plus six for two separate additions. At a ceiling of six, only the clips qualify.

To price each unit of change, use a rate such as `minimize={"units.fuse": {"per_unit": 2}, "units.clips": 3}`. This charges four points for changing the fuse quantity by two. Rates also work on dates, in calendar days. Set `minimize={}` to count operation fees alone.

`distinct_by` keeps the best verified plan for each combination of listed final values. In the scheduler, `distinct_by=["owner.ingest"]` reduces four assignments to two choices, one for each possible owner of ingest. You can also group by the entire visible result (`"view"`) or by which names change (`"changes"`).

## Ask for a range or a relationship

Suppose checkout must finish at or below $55, with shipping below tax. The total may rise temporarily, up to $62. State those rules in the request. The same basket code works unchanged.

```python
import sqlite3
import inverse
from inverse.examples import shop

db = sqlite3.connect(":memory:")
shop.seed(db)
options = inverse.preview(
    db, shop,
    where=[
        {"field": "total_cents", "op": "<=", "value": 5500},
        {"field": "shipping_cents", "op": "<", "other": "tax_cents"},
    ],
    always=[{"field": "total_cents", "op": "<=", "value": 6200}],
    preserve=["units.lamp", "units.cable", "service", "days_to_arrival"],
    minimize={"units.clips": 3, "units.fuse": 1, "units.bulb": 2},
    max_steps=2, max_observations=100,
)
print(options["frontier"])
# [{'steps': 1, 'cost': 3}, {'steps': 2, 'cost': 1}]
db.close()
```

Lower the `always` ceiling to 6000 and the cheaper two-step route disappears. A final `where` condition alone permits the temporary increase. Use two comparisons for a range, or `{"terms": {"subtotal_cents": 1, "tax_cents": 1}, "op": "<=", "value": 5500}` to bound a sum.

## Give an agent tools

Bind the trusted app and connection in the host. Register the function descriptions from `tools()` with your agent runtime and dispatch parsed calls to `call(name, arguments)`. Each session has its own budgets and pending choices.

```python
import sqlite3

from inverse import Agent
from inverse.examples import shop

db = sqlite3.connect(":memory:")
shop.seed(db)
host = Agent(db, shop, max_steps=2, max_evaluations=100, allow_apply=True)
definitions = host.tools()
view = host.call("inverse_observe", {})
options = host.call("inverse_preview", {
    "target": {"total_cents": 5500},
    "preserve": ["units.lamp", "units.cable", "service", "days_to_arrival"],
})
```

Apply is disabled by default. When enabled, `host.call("inverse_apply", {"plan_id": chosen_id})` accepts only an ID from that session's latest preview. The host controls who may make that call. Keep untrusted clients away from the raw Python and CLI plan interfaces.

## Read the result

- **found** means at least one alternative passed fresh replay. A partial search may still have missed a cheaper plan.
- **unknown** means a budget ran out before any plan could be verified.
- **unreachable** means all reachable states within the stated depth were exhausted under the forward contract. A longer plan might work.

`exhaustive` distinguishes complete and partial searches even when alternatives exist. Costs include final observation penalties and any requested operation fees. The `frontier` summarizes observed costs by depth, including candidates that might still need verification. Choose only from `plans`.

## Fit alternatives into a read budget

Set `max_observations` to cap calls to the calculation during preview. Search and verification share this budget. Each plan needs a fresh reading of the starting state and one after every operation.

For example, add `max_observations=75` to the first scheduler request. Search uses 63 reads and verification uses 12, three for each of the four assignments. The result has `exhaustive=false` because more actions remained to explore. A cap of 162 lets this example finish the search and verify all four.

Carom saves room for the cheapest plan it can verify so far. It fits as many additional distinct choices as possible up to `limit`, sometimes taking a shorter, costlier route for a later choice. Reserving reads can leave a cheaper plan undiscovered. Set `limit=1` to spend more of a tight budget looking for one low-cost plan.

When you specify both operation fees and a read cap, guided search first looks for a plan with room for its replay reads. It can then compare open routes using their quoted fees. A less expensive prefix gets a chance before extra alternatives consume the budget. It may still lead to a dead end. `stats.advance_quotes` counts prices checked ahead of execution, and `stats.action_cost_calls` includes every application price lookup. See the [ordering and cost limits](contract.md#looking-for-cheaper-routes-under-a-read-cap).

Inspect `stats.search_reads`, `stats.replay_reads` and their sum, `stats.output_reads`. Search reuses a reading only for an identical logical database state during that preview. `stats.observation_cache_hits` counts those savings. Apply always checks afresh.

## Budget all calls to the application

Use `max_cost` to limit what a plan changes or spends. Use `max_work` to limit the cost of **finding and verifying** plans. Each call to `observe`, `actions`, `apply` or an app's optional `action_cost` costs one work unit by default. Set higher weights for slow callbacks.

```python
import sqlite3
import inverse
from inverse.examples import shop

db = sqlite3.connect(":memory:")
shop.seed(db)
result = inverse.preview(
    db, shop, target={"total_cents": 5500},
    preserve=["units.lamp", "units.cable", "service", "days_to_arrival"],
    max_steps=2, max_work=200, work_costs={"apply": 5},
)
stats = result["stats"]
assert stats["search_work"] + stats["replay_work"] == stats["work"] <= 200
assert result["plans"]
db.close()
```

Here verification of a two-step plan costs 15 work units. It takes three readings, two permission lists and two operations. Adding `action_costs="app"` on an adapter with a price lookup adds two fresh quotes. Even unused advance quotes, rejected operations and reconstruction of earlier steps count against the preview budget. A separate explicit apply always runs afresh.

If a price lookup is expensive, try `max_advance_quotes=0`. This keeps the guided search and prices each attempted action on demand. It can leave room to test more choices, or miss a cheaper one that advance pricing would have prioritized. All verification prices are still checked.

Pass `max_work` and `work_costs` to `Agent` to set host limits. The agent can request a smaller budget. A work limit can leave a search incomplete even when there are spare reads. See [how the budgets interact](contract.md#sharing-a-work-budget).

The engine uses measured single-operation effects and SQL dependencies to prioritize candidates. Interactions can defeat those predictions. Only forward execution determines eligibility and effects.

[Integrate an app, interpret evidence and understand the limits](contract.md) · [Scheduler](../inverse/examples/schedule.py) · [Basket](../inverse/examples/shop.py)

Run the suite with `python -m unittest discover -s tests -v`.
