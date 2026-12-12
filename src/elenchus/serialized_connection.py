"""One call at a time on a DuckDB connection that several threads share.

The server keeps one connection per database file — `platform.duckdb`,
and one per dialectic — and FastAPI answers requests on a pool of
threads, so two requests can reach the same connection in the same
instant. A bare DuckDB connection is not made for that:

- **DuckDB 1.x** lets the calls through, and `execute()` and the
  `fetch*()` that follows share result state on the connection. Two
  threads interleaving read each other's rows, or none: measured through
  the routes as `IndexError`, `TypeError`, "No open result set" and a
  `ConversionException` on a value from the other request's query —
  about one request in ten under six readers and a writer on one
  dialectic, none at an ordinary pace.
- **DuckDB 2.x** refuses the second call outright
  (`ResourceInUseException`: "connection is busy with another call; it
  refuses instead of waiting") — one request in three with two browser
  tabs polling one dialectic.

Neither shows in a test suite that sends one request at a time.

`SerializedConnection` puts a reentrant lock around every call and
**fetches the rows before it lets go**, so what the caller holds is a
list in memory (`BufferedResult`) and no later `fetchone()` can meet
another thread's query. The platform connection has worked this way
since random 401s under concurrent browser load were traced to it; the
per-dialectic connections did not until DuckDB 2 turned the same fault
from rare to constant.

What this is not: isolation between a transaction and a reader. A
`BEGIN … COMMIT` is several calls, and another thread's call can run
between two of them, on the same connection and therefore inside that
transaction — a read sees the turn half-applied for those milliseconds,
exactly as it did before. Code that must not land inside a turn's
transaction still takes the per-base `handle.lock` (the study's text
routes do). A dump or other long read beside live traffic uses
`cursor()`: a separate connection to the same database, which sees only
committed state.

This module imports nothing of the platform, so `material_base.py` and
`db/registry.py` can both use it.
"""

from __future__ import annotations

import threading

import duckdb


class BufferedResult:
    """The rows of one statement, already fetched under the lock, with
    the column description it came with. `fetchone()` / `fetchall()` /
    iteration read from memory."""

    __slots__ = ("_i", "_rows", "description")

    def __init__(self, rows: list, description=None):
        self._rows = rows
        self._i = 0
        self.description = description

    def fetchone(self):
        if self._i < len(self._rows):
            row = self._rows[self._i]
            self._i += 1
            return row
        return None

    def fetchall(self) -> list:
        rest = self._rows[self._i :]
        self._i = len(self._rows)
        return rest

    def fetchmany(self, size: int = 1) -> list:
        rest = self._rows[self._i : self._i + size]
        self._i += len(rest)
        return rest

    def __iter__(self):
        return iter(self.fetchall())


class SerializedConnection:
    """A DuckDB connection that takes one call at a time (module
    docstring). `lock` is reentrant, so a caller that already holds it —
    the platform's writers hold theirs around a whole change — nests
    without deadlock."""

    def __init__(self, con, lock: threading.RLock | None = None):
        self._con = con
        self._lock = lock if lock is not None else threading.RLock()

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def _buffer(self, rel) -> BufferedResult:
        description = getattr(rel, "description", None)
        try:
            rows = rel.fetchall()
        except duckdb.InvalidInputException as e:
            # A statement that leaves no result set to read. Every kind
            # this application runs returns rows or an empty list on
            # DuckDB 1.4 to 2.0, so this is a guard, and a narrow one:
            # any other error while fetching is a real one and is raised.
            if "result set" not in str(e).lower():
                raise
            rows = []
        return BufferedResult(rows, description)

    def execute(self, sql: str, parameters=None) -> BufferedResult:
        with self._lock:
            rel = (
                self._con.execute(sql, parameters)
                if parameters is not None
                else self._con.execute(sql)
            )
            return self._buffer(rel)

    def executemany(self, sql: str, parameters) -> BufferedResult:
        with self._lock:
            self._con.executemany(sql, parameters)
            return BufferedResult([])

    def cursor(self):
        """A separate connection to the same database, for one thread's
        own use (a dump, a long read): it sees committed state only and
        is not serialized with this one. Made under the lock, because
        asking a busy connection for one is itself a call on it."""
        with self._lock:
            return self._con.cursor()

    def close(self) -> None:
        with self._lock:
            self._con.close()

    def __getattr__(self, name):
        # Anything else is read from the real connection. Nothing in the
        # application calls another method that runs a query; one that
        # did would have to be added above, under the lock.
        return getattr(self._con, name)


def serialized(con) -> SerializedConnection:
    """`con` behind a lock of its own. Idempotent."""
    return con if isinstance(con, SerializedConnection) else SerializedConnection(con)
