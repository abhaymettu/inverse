# Inverse

**Ask for a different calculated result and see which edits get you there.**

Inverse is a Python library for SQLite apps. It tries your app’s own operations on copies, ranks the alternatives and replays each plan before showing it to you.

[Try it](#try-it) · [Guide](docs/guide.md) · [Adapters](docs/contract.md) · [MIT](LICENSE)

<p>
  <picture>
    <source media="(max-width: 767px)" srcset="docs/hero-small.svg">
    <img src="docs/hero.svg" alt="Four ways to finish on February 19 instead of March 5, 2027. Giving audit to Bo and export to Dia costs 2 points. Each 6-point plan gives ingest to Dia and moves audit to Bo, transform to Bo or transform to Chen. All keep the team, estimates, leave and other commitments fixed.">
  </picture>
</p>

The scheduler knows how to forecast a finish date. It has no rule for moving one up two weeks. Inverse found four ways to do it in two handoffs.

## How it works

**Tell it what has to stay true.** Keep the same team, estimates, time off and other bookings after every move. Ask for February 19 at the end.

**Price the disruption.** Handing off ingest costs five points. Every other handoff costs one. The two-point plan leaves ingest alone.

**Inspect the replay.** Each plan lists the operations, changed fields and affected tables at every step. A preview leaves the original database alone.

## Try it

Use Python 3.11+ with SQLite 3.37+ in a fresh virtual environment. From the repository root, install the library and run the in-memory scheduler. The core uses only the standard library.

```sh
python -m pip install .
python examples/earlier.py
```

```text
2  audit → Bo, export → Dia
6  audit → Bo, ingest → Dia
6  ingest → Dia, transform → Bo
6  ingest → Dia, transform → Chen
Verified finish 2027-02-19
Stored finish   2027-03-05
```

Change the date or penalties in [schedule.json](examples/schedule.json) and run it again. Check `exhaustive` before ruling out cheaper plans. A search that runs out of budget with no verified choice returns `unknown`.

## Use it in your app

Supply three functions to [read the result, list permitted operations and run one](docs/contract.md). Keep them deterministic and confine all effects to the supplied SQLite connection.

```python
goal = {"available_units": 40}
report = inverse.preview(
    db, app, target=goal,
    preserve=["case_size"],
    max_steps=2,
)
```

[Run the stock example](docs/contract.md#integrating-a-local-application) or [give an agent preview tools](docs/guide.md#give-an-agent-tools). Only an explicit `inverse.apply` commits a plan. It checks the starting state and replays under a write lock. A mismatch rolls back the transaction. There’s no undo after a successful commit.

## Two other apps

In [**Django Oscar**](examples/workshop/), Inverse found six ways to bring a £219 order down to £205 or less. Each differs in delivered price or quantities of supplies.

Counting supplies before pricing cut the preview from 69 invoices to 51, including 16 for replay. A custom search needed 25. Skipping an invoice can hide a second reason a basket failed.

In [**MiniGrid DoorKey**](examples/doorkey/), the shortest win took seven turns. The default search budget found that win but missed three ways to finish with the key on the floor. A direct search was faster on this board.
