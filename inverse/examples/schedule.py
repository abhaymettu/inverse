"""A resource-constrained forecast for a migration team. No planner imports."""

from datetime import date, timedelta


def seed(db):
    db.executescript("""
        CREATE TABLE people(name TEXT PRIMARY KEY);
        CREATE TABLE skills(person REFERENCES people, skill TEXT,
                            PRIMARY KEY(person, skill));
        CREATE TABLE tasks(name TEXT PRIMARY KEY, skill TEXT, owner REFERENCES people,
                           days INTEGER CHECK(days > 0), priority INTEGER UNIQUE);
        CREATE TABLE needs(task REFERENCES tasks, prerequisite REFERENCES tasks,
                           PRIMARY KEY(task, prerequisite));
        CREATE TABLE absence(person REFERENCES people, day TEXT, PRIMARY KEY(person, day));
        CREATE TABLE bookings(project TEXT, person REFERENCES people, day TEXT,
                              PRIMARY KEY(project, day), UNIQUE(person, day));
        CREATE TABLE project(start TEXT);
        INSERT INTO project VALUES ('2027-02-01');
        INSERT INTO people VALUES ('Ari'), ('Bo'), ('Chen'), ('Dia');
        INSERT INTO skills VALUES
            ('Ari','data'), ('Ari','ops'), ('Bo','data'), ('Bo','ops'),
            ('Chen','ops'), ('Chen','docs'), ('Dia','data'), ('Dia','release');
        INSERT INTO tasks VALUES
            ('ingest',   'data',   'Ari', 6, 1),
            ('transform','ops',    'Ari', 4, 2),
            ('export',   'data',   'Ari', 5, 3),
            ('audit',    'ops',    'Ari', 5, 4),
            ('mapping',  'data',   'Bo',  3, 5),
            ('runbook',  'docs',   'Chen',2, 6),
            ('release',  'release','Dia', 5, 7);
        INSERT INTO needs VALUES
            ('transform','ingest'), ('audit','export'), ('runbook','mapping'),
            ('release','transform'), ('release','audit'), ('release','runbook');
        INSERT INTO absence VALUES ('Bo','2027-02-04'), ('Dia','2027-02-09');
        INSERT INTO bookings VALUES ('Orchard','Chen','2027-02-01'),
            ('Orchard','Chen','2027-02-02'), ('Atlas','Chen','2027-02-08');
    """)


def actions(db):
    for task, owner in db.execute("""
        SELECT t.name,s.person FROM tasks t JOIN skills s ON t.skill=s.skill
        WHERE s.person<>t.owner ORDER BY t.name,s.person
    """):
        yield {"op": "assign", "task": task, "to": owner}
    for project, day, owner in db.execute("""
        SELECT b.project,b.day,p.name FROM bookings b CROSS JOIN people p
        WHERE NOT EXISTS (SELECT 1 FROM bookings WHERE person=p.name AND day=b.day)
          AND NOT EXISTS (SELECT 1 FROM absence WHERE person=p.name AND day=b.day)
        ORDER BY b.day,p.name
    """):
        yield {"op": "cover", "project": project, "day": day, "to": owner}


def apply(db, action):
    if action["op"] == "assign":
        db.execute("UPDATE tasks SET owner=:to WHERE name=:task", action)
    elif action["op"] == "cover":
        db.execute("UPDATE bookings SET person=:to WHERE project=:project AND day=:day", action)
    else:
        raise ValueError("Unknown scheduling operation")


def observe(db):
    start = date.fromisoformat(db.execute("SELECT start FROM project").fetchone()[0])
    tasks = list(db.execute("SELECT name,owner,days FROM tasks ORDER BY priority"))
    deps = list(db.execute("SELECT task,prerequisite FROM needs"))
    leave = [list(r) for r in db.execute("SELECT * FROM absence ORDER BY person,day")]
    booked = [list(r) for r in db.execute("SELECT * FROM bookings ORDER BY project,day")]
    unavailable = {(p, date.fromisoformat(d)) for p, d in leave}
    unavailable.update((p, date.fromisoformat(d)) for _, p, d in booked)
    remaining = {name: days for name, _, days in tasks}
    finish = {}
    day = start
    while remaining:
        if day.weekday() < 5:
            # At most one task per available person. A dependency completed
            # today can only release work tomorrow.
            busy = set()
            for name, owner, _ in tasks:
                if name not in remaining or owner in busy or (owner, day) in unavailable:
                    continue
                if any(prereq in remaining for task, prereq in deps if task == name):
                    continue
                busy.add(owner)
                remaining[name] -= 1
            for name in list(remaining):
                if remaining[name] == 0:
                    finish[name] = day.isoformat()
                    del remaining[name]
        day += timedelta(days=1)
        if (day - start).days > 3650:
            raise ValueError("Invalid dependencies or forecast exceeds ten years")
    return {
        "project_end": max(finish.values()),
        "team": [name for (name,) in db.execute("SELECT name FROM people ORDER BY name")],
        "estimates": {name: days for name, _, days in tasks},
        "leave": leave,
        "other_commitments": booked,
        **{f"owner.{name}": person for name, person, _ in tasks},
        **{f"finish.{name}": when for name, when in finish.items()},
    }
