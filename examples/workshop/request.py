"""The whole request. All money in pence. Score is handling effort, lower is better."""


def request(budget, people, steps=2, checks=1000, exact=False):
    supplies = ["PAD", "PEN", "INK"]
    return {
        "where": [{"field": "total", "op": "<=", "value": budget}],
        "always": [{"field": key, "op": ">=", "value": people} for key in supplies],
        "target": {key: people for key in supplies} if exact else {},
        "preserve": ["GUIDE", "shipping"],
        "minimize": {"packs": {"per_unit": 1}},
        "action_costs": [{"match": {}, "cost": 3}],
        "distinct_by": ["total", *supplies],
        "max_steps": steps,
        "max_evaluations": checks,
        "limit": 8,
    }
