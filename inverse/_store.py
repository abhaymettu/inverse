"""Private forward runs and logical database identity for ordinary SQLite tables."""

import json
import sqlite3 as sql
from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from hashlib import sha256

from ._data import AdapterError, encode, validate


def idle(db):
    if sql.sqlite_version_info < (3, 37):
        raise AdapterError("SQLite 3.37 or later is required for complete table enumeration")
    if db.row_factory not in (None, sql.Row) or db.text_factory is not str:
        raise ValueError("Use the standard sqlite3 text factory and tuple or sqlite3.Row results")
    if db.in_transaction:
        raise ValueError("Use a dedicated, idle connection. Commit or roll back your work first.")
    if any(row[1] not in ("main", "temp") for row in db.execute("PRAGMA database_list")):
        raise ValueError("Attached databases are outside the single-database contract")
    if db.execute("SELECT 1 FROM sqlite_temp_master LIMIT 1").fetchone():
        raise ValueError("Temporary objects are outside the single-database contract")


@contextmanager
def snapshot(db):
    with closing(sql.connect(":memory:", isolation_level=None)) as copy:
        db.backup(copy)
        copy.row_factory = db.row_factory
        copy.execute("PRAGMA foreign_keys = ON")
        yield copy


@contextmanager
def transaction(db, *, write=False):
    """Take the write lock before comparing state. Leave pending caller work alone."""
    idle(db)
    if write and db.execute("PRAGMA main.journal_mode").fetchone()[0] == "off":
        raise AdapterError("Cannot apply with SQLite rollback journaling disabled")
    previous = db.execute("PRAGMA foreign_keys").fetchone()[0]
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            if write:
                db.execute("COMMIT")
        finally:
            if db.in_transaction:
                db.execute("ROLLBACK")
    finally:
        if not previous:
            db.execute("PRAGMA foreign_keys = OFF")


@dataclass
class Access:
    reads: set = field(default_factory=set)
    writes: set = field(default_factory=set)


@contextmanager
def access(db, *, writable=False):
    """Collect SQL dependencies. Guard accidental transaction and schema changes.

    Adapters run in-process and must be trusted. SQLite's authorizer runs on
    statement preparation. Installing it afresh also invalidates cached statements.
    """
    trace = Access()

    def authorize(code, table, column, schema, source):
        if code in (sql.SQLITE_SELECT, sql.SQLITE_FUNCTION, sql.SQLITE_RECURSIVE):
            return sql.SQLITE_OK
        if code == sql.SQLITE_READ:
            trace.reads.add((table, column))
            return sql.SQLITE_OK
        if writable and code in (sql.SQLITE_UPDATE, sql.SQLITE_INSERT, sql.SQLITE_DELETE):
            trace.writes.add((table, column))
            return sql.SQLITE_OK
        return sql.SQLITE_DENY

    db.set_authorizer(authorize)
    try:
        yield trace
    finally:
        db.set_authorizer(None)


@dataclass(frozen=True)
class _Staged:
    first: dict
    finish: Callable[[], dict]


def staged(first, finish):
    """Expose cheap fields now and compute the rest on demand in this same read."""
    if not callable(finish):
        raise AdapterError("staged requires a callable to finish the observation")
    return _Staged(first, finish)


@dataclass(frozen=True)
class Skipped:
    reasons: tuple[str, ...]


def _fields(value):
    validate(value)
    if type(value) is not dict:
        raise AdapterError("Observation fields must be a JSON object")
    return json.loads(encode(value))


def observe(db, app, *, reject=None):
    with access(db) as trace:
        view = app.observe(db)
        if not isinstance(view, _Staged):
            return _fields(view), trace.reads
        first = _fields(view.first)
        if reject is not None and (reasons := reject(first)):
            return Skipped(reasons), trace.reads
        rest = _fields(view.finish())
        if first.keys() & rest.keys():
            raise AdapterError("Observation stages must return disjoint fields")
        return first | rest, trace.reads


def actions(db, app):
    with access(db):
        choices = set()
        for action in app.actions(db):
            validate(action)
            if type(action) is not dict or not action:
                raise AdapterError("actions(db) must yield nonempty objects")
            choices.add(encode(action))
        return sorted(choices)


def perform(db, app, key):
    with access(db, writable=True) as trace:
        app.apply(db, json.loads(key))
    if not db.in_transaction:
        raise AdapterError("Operations must leave the engine transaction open")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise AdapterError("Operation left a foreign key violation")
    return trace


def quote(name):
    return '"' + name.replace('"', '""') + '"'


class State:
    """Hash logical contents, including unobserved rows, BLOBs and sequences.

    Physical page layouts and journal headers differ after backup and commit.
    Use ordered SQL rows both for identity and for reporting changed records.
    """

    def __init__(self, db, *, details=False):
        self.rows = {}
        h = sha256()
        for pragma in ("user_version", "application_id"):
            h.update(repr(db.execute(f"PRAGMA main.{pragma}").fetchone()[0]).encode())
            h.update(b"\n")
        for row in db.execute(
            "SELECT type,name,tbl_name,sql FROM main.sqlite_schema ORDER BY type,name"
        ):
            h.update(repr(tuple(row)).encode() + b"\n")
        tables = sorted(
            (name, kind, no_rowid)
            for _, name, kind, _, no_rowid, _ in db.execute("PRAGMA main.table_list")
            if name != "sqlite_schema"
        )
        for name, kind, no_rowid in tables:
            if kind == "view":
                continue
            if kind != "table":
                raise AdapterError("Only regular SQLite tables and views are supported")
            q = quote(name)
            cols = list(db.execute(f"PRAGMA main.table_xinfo({q})"))
            if no_rowid:
                keys = [quote(c[1]) for c in sorted(cols, key=lambda c: c[5]) if c[5]]
            else:
                names = {c[1].lower() for c in cols}
                aliases = [a for a in ("rowid", "_rowid_", "oid") if a not in names]
                if not aliases:
                    raise AdapterError(f"No accessible rowid for {name}")
                keys = aliases[:1]
            order = ",".join(keys)
            h.update(repr(name).encode() + b"\n")
            if details:
                self.rows[name] = {}
            for row in db.execute(f"SELECT {order},* FROM main.{q} ORDER BY {order}"):
                data = repr(tuple(row)).encode()
                h.update(data + b"\n")
                if details:
                    self.rows[name][tuple(row[: len(keys)])] = sha256(data).digest()
        self.id = h.hexdigest()

    def changes(self, later):
        result = {}
        for table, old in self.rows.items():
            new = later.rows[table]
            if old != new:
                result[table] = {
                    "inserted": len(new.keys() - old.keys()),
                    "deleted": len(old.keys() - new.keys()),
                    "updated": sum(new[k] != old[k] for k in new.keys() & old.keys()),
                }
        return result


class Prefixes:
    """Keep a bounded set of private SQL checkpoints for this preview only."""

    max_entries = 16
    max_bytes = 8 * 1024 * 1024

    def __init__(self, base, root):
        self.base = base
        self.root = root
        self.copies = {}
        self.size = 0
        self.page = base.execute("PRAGMA main.page_size").fetchone()[0]

    def close(self):
        for copy, _ in self.copies.values():
            copy.close()
        self.copies.clear()

    def get(self, state):
        if state == self.root:
            return self.base
        if state in self.copies:
            item = self.copies.pop(state)
            self.copies[state] = item
            return item[0]
        return None

    def keep(self, db, parent, child):
        # Commit only on the private working copy, and only if we can restore
        # its parent without replaying operations. Otherwise let it roll back.
        if not self.max_entries or child in self.copies:
            return
        source = self.get(parent)
        if source is None:
            return
        size = self.page * db.execute("PRAGMA main.page_count").fetchone()[0]
        if size > self.max_bytes:
            return
        db.commit()
        copy = sql.connect(":memory:", isolation_level=None)
        try:
            db.backup(copy)
            source.backup(db)
        except BaseException:
            copy.close()
            raise
        self.copies[child] = (copy, size)
        self.size += size
        while len(self.copies) > self.max_entries or self.size > self.max_bytes:
            expired, used = self.copies.pop(next(iter(self.copies)))
            expired.close()
            self.size -= used
