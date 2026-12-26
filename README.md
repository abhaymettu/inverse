# Inverse

Give an agent a desired result in an application. Inverse finds permitted actions that produce it, shows what else would change, and checks the plan by running it against the application.

A team wants to finish a project two weeks earlier. The end date is calculated. Which tasks could move without changing the team, estimates, approved leave or commitments to other projects?

The engineering goal is one engine for that question and edits to unrelated computed views. The application supplies observations and normal actions. Supplying the inverse by hand would defeat the point.

## What counts

- Replay each alternative from the same snapshot. Report the changes, cost and any competing way to achieve the goal.
- Detect obsolete plans before applying them. A failed plan must leave the original state untouched.
- Distinguish exhausted search budgets from proven impossibility within explicit bounds.
- Measure the work required to integrate an unfamiliar application and the cost of finding valid plans.
