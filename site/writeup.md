# What would have to change for this to finish two weeks earlier?

The finish date is the one field I want to edit and the one field the scheduler should never let me type over. The people, the work and the calendar have to add up to that date again tomorrow.

I built Inverse to let someone ask for a change to a calculated result. The developer gives it the operations the app already allows and a way to read the result. The person asking gets back several ways to do it, what each one costs and what else would change.

In the [schedule example](../examples/earlier.py), the forecast says March 5. I asked for February 19 with the same people, estimates, days off and other commitments. Four pairs of handoffs worked. Three involved handing off the first task, which I’d priced at five points. Moving the audit and the export instead cost two points in total.

## The first move can look wrong

I set up a local store in Django Oscar with a £219 workshop order. Bring it down to £205, keep free delivery and leave enough supplies for 24 people at every step. Change at most two lines.

The plan Inverse returned for the cheapest order starts by buying more ink. An extra pack costs £17 and qualifies the order for an £18 discount. Now the bill is £218. Dropping one pack of pads brings it down to £200.

There’s also a £201 option that only changes the pads. I’d take that one if a second edit cost me more than a pound. Inverse shows both because the price on the invoice and the cost of changing the order are separate things.

## When can you skip the calculation?

At £218 the order still misses the target. Reject it there and I lose this sequence. I could still get the same receipt by changing the pads first. But if the first change leaves only 18 people with pads, I already know the plan failed. Even if a later edit buys them back, the request said to keep enough at every step.

That distinction lets the store count packs before it runs discounts, freight and the final total. The adapter gives Inverse the counts and a function to finish calculating the invoice. Inverse can skip that function when the counts alone prove a step broke a rule.

I kept a less obvious expense. Early in the search, Inverse tries individual edits to learn which ones affect the result. Even a rejected edit can teach it something. During that phase it still asks for the complete invoice. A short search can use its whole budget there and save nothing.

On this order both versions made 69 observations. The one that counted packs first needed 51 invoices. I grouped the answers by delivered price and the quantities of pads, pens and ink. Buying the ink first or changing the pads first counts as one choice if the basket ends up the same. I kept the lowest handling score in each group.

Both versions returned the same six plans, in the same order. Both spent 16 invoices replaying the choices from the original basket. One rejected basket would also have lost free delivery. The version that skipped its invoice couldn’t tell me that.

## What I’d use instead for this store

A [short search written just for this basket](../examples/workshop/batch.py) needed 25 invoices and ran faster. It knows the stock and offers stay fixed. It can keep a list of quantities it has already priced and leave the workbooks out of the search altogether. It doesn’t submit the edits through the forms or replay the answers. If you know the quantities, one ordinary Oscar form submission will do.

I tried five requests on that same store. The direct search and Inverse agreed on the delivered totals, coverage and best handling scores for all 14 choices. I checked the quantities and receipts through Oscar’s normal formset. The [comparison](../examples/workshop/README.md) includes a request with no solution within two edits.

What carries over to another app is the part that takes a request, tries operations on copies and checks each proposed sequence by running it again. When you pick one, Inverse takes a write lock and checks that the original still matches. If the next operation has different effects, the transaction rolls back.

## Where it stops

I tried the same planner on a [MiniGrid room](../examples/doorkey/README.md). A key on the floor, a key in your hand and a key you’ve dropped somewhere else make the same button do different things. The adapter had to save the whole board, what the player held and how many turns had passed. It sees more than a player does.

With the default 1,000 evaluations, Inverse found the seven-turn win and missed three ways to win with the key on the floor. At 10,000 it matched all four choices from a faster direct search. A verified plan tells you that route works. It takes a separate check to know whether you’ve seen the best one.

[Try the scheduler](../README.md) with Python and SQLite. The [adapter contract](../docs/contract.md) assumes a deterministic application whose effects stay in one local database. Rolling back a transaction can’t unsend an email.
