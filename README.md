<a name="inverse"></a>

# Carom (formerly Inverse)

**Removing a £16 pack of pens raised the bill by £5.** Dropping six pads took a £219 workshop order down to £201. Cutting the pens too left seven small packs, one short of a £21 rebate.

Give Carom a target and the rules to keep. This Python library tried [Django Oscar’s basket edits](examples/workshop/) on SQLite copies and verified six ways to supply 24 people for £205 or less.

<p>
  <picture>
    <source media="(max-width: 767px)" srcset="docs/hero-small.svg">
    <img src="docs/hero.svg" alt="Workshop for 24, £205 limit. The £219 order starts with £240 of goods and a £21 discount. Dropping six pads and six pens loses the discount and costs £206. Two verified alternatives are dropping six pads for £201 or adding twelve ink sets then dropping six pads for £200.">
  </picture>
</p>

The £201 plan takes one edit. The £200 plan starts by **buying more ink**. A £17 pack of 12 ink sets earns an £18 discount. Both keep all 30 workbooks, free delivery and supplies for 24 people at every step.

I applied the £200 plan to the sample store, then tried the £201 plan from the same preview. Carom left the £200 order intact.

> The database changed since preview. No changes applied. Preview again.

## When would you write your own solver?

If you know the quantities, submit the form once. For a fixed question, a SQL query or a [small search over quantities](examples/workshop/batch.py) can be faster. The custom search priced fewer baskets and ran faster here.

Use Carom when the question changes. Ask for exactly 30 of each supply, or put a cost on changing a line. You can change the [request](examples/workshop/request.py) without duplicating the store’s discount rules or trying combinations by hand.

<a name="how-inverse-searches-replays-and-commits-a-plan"></a>

## How Carom searches, replays and commits a plan

Your [adapter](docs/contract.md#integrating-a-local-application) supplies three functions. `observe(db)` reads the result, `actions(db)` lists every edit allowed now and `apply(db, action)` performs one.

In the [built-in shop](inverse/examples/shop.py), the basket costs 5,960 cents. Which single edit gets it to 5,500 without changing the three-day delivery time?

The Python module and the command are both still called `inverse`.

```python
import sqlite3
import inverse
from inverse.examples import shop
db = sqlite3.connect(":memory:")
shop.seed(db)
report = inverse.preview(
    db, shop,
    target={"total_cents": 5500},
    preserve=["days_to_arrival"],
    max_steps=1,
)
db.close()
```

The first plan in `report["plans"]` adds clips. The extra 400 cents of goods and 40 cents of tax eliminate a 900-cent shipping fee. The original basket still costs 5,960 cents.

[Storage](inverse/_store.py) takes an in-memory SQLite backup and runs trials in transactions on a working copy. It caches private checkpoints by schema and row contents. Two orders with the same total can have different stock reservations.

The [guide](inverse/_guide.py) uses measured effects and overlapping SQL reads and writes to rank edits. The [search engine](inverse/_engine.py) returns a plan only after replay on a fresh copy reproduces the state and effects of every step.

### What if the basket changes after preview?

To commit one plan, `inverse.apply` takes a write lock with `BEGIN IMMEDIATE` before checking the starting state. It checks permissions, costs and effects again as it goes. A [mismatch rolls back the whole transaction](tests/test_engine.py). A successful commit has no built-in undo.

## Which edits can you rule out early?

In Oscar, the extra ink leaves the order at £218. That’s fine because the £205 ceiling applies at the end. An edit that leaves only 18 pads breaks the headcount rule immediately, even if the next edit would fix it.

That distinction lets the [Oscar adapter](examples/workshop/adapter.py) count supplies before it calculates an invoice. On the £205 request, all three searches agreed on the same six combinations of price and supply counts within two edits.

| Search | Invoices |
| --- | ---: |
| Price every read | 69 |
| Count supplies first | 51 |
| Custom search | 25 |

[Counting first](docs/contract.md#deferring-an-expensive-calculation) skipped 18 invoices and kept all 16 replay invoices. It also hid a second reason one basket failed. That basket would have lost free delivery.

The custom search assumes stock and offers stay fixed. It prices each eligible basket once and skips the forms and separate replay. The [comparison](examples/workshop/compare.py) checks the answers through Oscar’s formset outside those counts.

## Which plans did the search miss?

On the [MiniGrid DoorKey board](examples/doorkey/), the default 1,000 evaluations found a seven-turn win. At 10,000, Carom also found three ways to win with the key on the floor. [Direct breadth-first search](examples/doorkey/ordinary.py) ran faster here because waiting never helps and it can discard later visits.

Check [`exhaustive`](docs/guide.md#read-the-result) before ruling out a cheaper plan. If the budget runs out before any plan passes replay, the answer is `unknown`. For 30 people on £204, one evaluation returned `unknown`. After 40, Carom had exhausted the two-edit search and returned `unreachable`.

## Move a finish date up two weeks

Reassign pipeline tasks among teammates to move the finish from 2027-03-05 to 2027-02-19 with the lowest handoff penalty.

From the checkout with Python 3.11+ and SQLite 3.37+, run the in-memory scheduler. No installation required.

```sh
python3 -m examples.earlier
```

You’ll see four pairs of handoffs costing 2, 6, 6 and 6 points, then these two lines.

```text
Verified finish 2027-02-19
Stored finish   2027-03-05
```

Giving audit to Bo and export to Dia avoids the five-point cost of moving ingest. Change the [date or penalties](examples/schedule.json) and try again.

<details>
<summary>Installation, tests and comparisons</summary>

From the repo root in a fresh virtual environment, run

```sh
python -m pip install .
python examples/earlier.py
python -m unittest discover \
  -s tests -v
```

Expect the same plans and a suite ending in `OK`. See [AGENTS.md](AGENTS.md) for setup. [Django Oscar](examples/workshop/) and [MiniGrid](examples/doorkey/) have separate Python 3.12 installs. Run `python compare.py` in each example directory.

</details>

## What can run on a copy?

Use trusted, deterministic Python code in one process with one small SQLite database. Keep all effects on the supplied connection. A rollback can’t unsend an email.

[Adapter contract](docs/contract.md) · [Usage guide](docs/guide.md) · [MIT license](LICENSE)
