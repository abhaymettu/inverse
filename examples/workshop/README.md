# Fit a workshop order into £205

A £219 order has to supply 24 people. Keep all 30 workbooks and free freight. Every intermediate basket must still have enough pads, pens and ink. You can change at most two lines.

## Try the store

From this directory with Python 3.12, create a local sample using [Django Oscar](https://github.com/django-oscar/django-oscar). The first run installs the optional dependencies and runs real migrations. Use fresh filenames.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install ../.. -r requirements.txt
python workshop.py init store.sqlite
python workshop.py preview store.sqlite choices.json --people 24 --budget 205
```

The preview leaves the basket alone. Each option below changes a quantity **to** the given number of packs. The score charges three points per edit plus the absolute change in the total number of packs. The request groups plans by delivered price and the counts of pads, pens and ink. Only the lowest-scoring plan in each group appears here.

| Option | Score | Delivered | Pads | Pens | Ink | Set in order |
| ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | 4 | £201 | 24 | 30 | 30 | PAD-6=2 |
| 2 | 4 | £203 | 30 | 24 | 30 | PEN-6=2 |
| 3 | 6 | £205 | 30 | 30 | 36 | INK-12=2, INK-6=2 |
| 4 | 6 | £200 | 24 | 30 | 42 | INK-12=2, PAD-6=2 |
| 5 | 6 | £202 | 30 | 24 | 42 | INK-12=2, PEN-6=2 |
| 6 | 6 | £205 | 24 | 42 | 30 | PAD-6=2, PEN-12=2 |

Option 1 moves one line. Option 4 saves another pound. Buying the extra pack of ink costs £17 but qualifies for an £18 discount. The first edit takes the total to £218. Dropping one pack of pads then takes it to £200.

Try different requests **before** applying one. Exactly 30 of each supply fits £210. At £204 even 30 or more is unreachable in two edits. With just one evaluation the answer is unknown.

```sh
python workshop.py preview store.sqlite exact.json --people 30 --budget 210 --exact
python workshop.py preview store.sqlite tight.json --people 30 --budget 204
python workshop.py preview store.sqlite short.json --people 30 --budget 204 --checks 1
```

Inspect the steps and effects in your own trusted report. This commits option 4 to the sample only. The new process reads the stored order back through Oscar. Reusing the old report now fails as stale.

```sh
python workshop.py apply store.sqlite choices.json --choose 4
python workshop.py show store.sqlite
```

Expect a £239 subtotal, £21 and £18 discounts, free freight and a £200 total. If you know the quantities already, use Oscar’s own formset. One submission reaches the same receipt.

```sh
python workshop.py init manual.sqlite
python workshop.py manual manual.sqlite INK-12=2 PAD-6=2
```

## Compare the searches

Run `python compare.py` to generate a fresh store, time all three methods and check every choice against a real formset submission inside a rolled-back transaction. Both Inverse previews must agree on the complete plan list. The direct search must match every combination of delivered total, supply counts and best handling score.

| Order | Edits | Choices | Full invoices | Staged invoices | Direct invoices |
| --- | ---: | ---: | ---: | ---: | ---: |
| £205, at least 24 | 2 | 6 | 69 | 51 | 25 |
| £210, exactly 30 | 2 | 1 | 41 | 26 | 13 |
| £204, at least 30 | 2 | 0 | 38 | 23 | 13 |
| £195, at least 18 | 2 | 3 | 68 | 59 | 43 |
| £195, at least 24 | 3 | 4 | 194 | 113 | 57 |

Each invoice runs Oscar’s offers, shipping and total calculation. On the first request, 53 search reads and 16 replay reads cost 69 invoices with full observations. [Staging](../../docs/contract.md#deferring-an-expensive-calculation) skipped 18 calculations during search. All 16 replay invoices still ran. The read and work budgets are unchanged. One basket that failed an early check also lost free freight. Only the full calculation recorded that extra failure. Fewer invoices needn’t mean less elapsed time.

The [direct search](batch.py) won on both invoices and elapsed time here. It fixes the workbooks, tracks only quantity vectors and prices each eligible vector once. It assumes stock, offer rules and all other inputs are fixed. It skips the form operations and separate replay that Inverse performs. The independent formset checks and final commits are outside all three counts and timings.

## What the integration supplies

[app.py](app.py) seeds the catalogue, stock, offers and delivery rules. [adapter.py](adapter.py) lists positive quantities within stock, submits one BasketLineForm at a time and calls Oscar to price a basket. [request.py](request.py) supplies the goals and scoring in integer pence and handling points. Change the request without editing the adapter.

This example temporarily binds Django’s ORM to the SQLite connection supplied by Inverse and pins Django’s clock for reproducible timestamps and offers. Keep it in a single-purpose process on the seeded sample. It has no checkout, live inventory, customer data or external side effects.
