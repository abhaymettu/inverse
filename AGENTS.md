<a name="working-on-inverse"></a>

# Working on Carom

From the repository root, with Python 3.11+ and SQLite 3.37+ on a POSIX shell, run

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python examples/earlier.py
python -m unittest discover -s tests -v
```

Expect four plans with costs 2, 6, 6, 6 and a verified finish of 2027-02-19. The stored finish stays 2027-03-05. The suite ends in OK. Reinstall after edits to exercise the installed example. The core has no third-party runtime dependencies. The [Oscar](examples/workshop/) and [DoorKey](examples/doorkey/) checks have separate installs. All run on disposable data without accounts.

## Where to work

- Start with the [adapter and transaction contract](docs/contract.md) and [usage guide](docs/guide.md). Public exports are in `inverse/__init__.py`. The CLI and agent tools are in `cli.py` and `agent.py` in that package.
- `_engine.py` owns search and checked replay. `_store.py` owns snapshots, logical state identity and transaction boundaries. `_guide.py` may reorder work, never certify it. Check pricing, selection and budgets together when touching search.
- Keep the examples independent of the requested answer. Only the application knows the forward calculation and permitted operations. Keep expected outputs, competing solvers and trial data out of the adapter.
- Compare new search behavior against ordinary eager observations. Check the first price, ordered choices, work, reads, stops and bounds. Exercise interactions, repeated states, changed permissions, interrupted writes and stale plans. A skipped calculation still charges a read.

## Data and releases

Use trusted in-process adapters. Never point a test at a live database or call outside services during replay. Keep the original unchanged on preview. Applying a plan requires an explicit selection. After a failed apply, preserve intervening edits and preview again. Recreate sample files under fresh names to start over. A committed change needs an independent backup to undo.

The [schedule request](examples/schedule.json) drives the README command output. Check both receipt illustrations against [Oscar](examples/workshop/) options 1 and 4 for 24 people and £205. For the £206 miss, run these commands in the workshop directory after setup, using a fresh sample. The second command changes only that sample.

```sh
python workshop.py init miss.sqlite
python workshop.py manual miss.sqlite PAD-6=2 PEN-6=2
```

Expect no offers and free delivery.

Keep machine paths, databases, preview files and private records out of commits. No publishing credentials are needed for local work. Pushing or publishing requires separate authorization from the repository owner.
