# Inverse

Ask a local application for a different calculated result. Inverse tries permitted operations on private SQLite copies, ranks the alternatives, and shows what each one changed. Choosing a plan runs those same operations in one checked transaction.

The application provides three forward functions. It can calculate its outputs in Python, SQL, or both. The scheduler and shopping basket below use the same planner.

## Try it

Python 3.11+ and SQLite 3.37+ are required. The package has no runtime dependencies outside the standard library. From the checkout, install with `python -m pip install .` in a virtual environment. Use disposable local databases.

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
- **unknown** means a budget stopped the search before it found a solution.
- **unreachable** means all reachable states within the stated depth were exhausted under the forward contract. A longer plan might work.

`exhaustive` distinguishes complete and partial searches even when alternatives exist. Costs refer to changes in the final named observations. The engine uses measured single-operation effects and SQL dependencies to prioritize candidates. Interactions can defeat those predictions. Only forward execution determines eligibility and effects.

[Integrate an app, interpret evidence and understand the limits](docs/contract.md) · [Scheduler](inverse/examples/schedule.py) · [Basket](inverse/examples/shop.py)

Run the suite with `python -m unittest discover -s tests -v`.
