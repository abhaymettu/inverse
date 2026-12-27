"""Charge calls to the application separately from the price of a plan."""


class WorkLimit(Exception):
    """The next callback would spend work needed to verify a selection."""


def check_advance_limit(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("max_advance_quotes must be a nonnegative integer or None")


def rates(max_work, work_costs):
    costs = {"observe": 1, "actions": 1, "apply": 1, "action_cost": 1}
    if work_costs is not None:
        if type(work_costs) is not dict or work_costs.keys() - costs.keys():
            raise ValueError("work_costs must map adapter callback names to positive integers")
        if any(type(n) is not int or n < 1 for n in work_costs.values()):
            raise ValueError("work_costs must be positive integers")
        costs.update(work_costs)
    if max_work is not None and (type(max_work) is not int or max_work < costs["observe"]):
        raise ValueError("max_work must be an integer covering at least the initial observe")
    return costs


class Work:
    def __init__(self, cap, costs, dynamic):
        self.cap = cap
        self.costs = costs
        self.start = costs["observe"]
        self.step = self.start + costs["actions"] + costs["apply"]
        if dynamic:
            self.step += costs["action_cost"]
        self.used = self.start  # The baseline has already been read.

    def replay(self, selected):
        return len(selected) * self.start + sum(len(n.path) for n in selected) * self.step

    def charge(self, name, selection):
        after = self.used + self.costs[name]
        if self.cap is not None and after + self.replay(selection()[0]) > self.cap:
            raise WorkLimit
        self.used = after

    def capacity(self, reads, count):
        """Max replay reads for a fixed number of plans, under both budgets."""
        if self.cap is None:
            return reads
        # Each plan starts with one observe. Each additional read also needs
        # permission enumeration, an optional price lookup and an operation.
        by_work = count + (self.cap - self.used - count * self.start) // self.step
        return by_work if reads is None else min(reads, by_work)
