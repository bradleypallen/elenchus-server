"""
duckdb_dump.py — write a DuckDB `EXPORT DATABASE` dump that can
actually be loaded again.

`EXPORT DATABASE 'dir'` writes `schema.sql`, `load.sql` and one data
file per table, and `IMPORT DATABASE 'dir'` is meant to read them back.
It doesn't, for our per-base files: DuckDB writes views in alphabetical
order, and `base_sequents` is defined on `current_assessments`, so
`schema.sql` creates a view before the one it selects from and the
import stops at the first of them ("Table with name current_assessments
does not exist"). Every per-base dump written before 0.15.0 — in a
backup, a study export, a records archive — has that fault; it went
unnoticed because nothing ever loaded one.

`make_loadable` repairs a dump in place: it works out an order in
which every statement of `schema.sql` succeeds (by running them in a
scratch in-memory database, putting off the ones whose dependencies
aren't there yet) and rewrites the file in that order. Nothing else
changes — same statements, same data files — and a dump that was
already in a working order is left byte for byte as it was.
`export_database` is the two steps together, and what every dump the
platform writes should go through; `restore.py` calls `make_loadable`
on what it unpacks, so the older archives load too.

This module depends on nothing but DuckDB: `restore.py` runs on a
machine that has no server.
"""

from __future__ import annotations

import logging
import os

import duckdb

logger = logging.getLogger(__name__)


def sql_literal(path: str) -> str:
    """A path inside a single-quoted SQL string. `EXPORT DATABASE` and
    `IMPORT DATABASE` take no bound parameters, so the path is inlined;
    the only special character is the quote, which is doubled."""
    return path.replace("'", "''")


def make_loadable(dump_dir: str) -> bool:
    """Reorder `schema.sql` so that `IMPORT DATABASE` succeeds. Returns
    True if the file was rewritten. A schema for which no working order
    exists is left alone, with a warning: better the dump as DuckDB
    wrote it than one we guessed at."""
    path = os.path.join(dump_dir, "schema.sql")
    with open(path, encoding="utf-8") as f:
        original = f.read()
    scratch = duckdb.connect(":memory:")
    try:
        statements = [
            s.query.strip().rstrip(";").strip() for s in scratch.extract_statements(original)
        ]
        pending = [q for q in statements if q]
        first_pass = list(pending)
        ordered: list[str] = []
        while pending:
            put_off: list[str] = []
            for q in pending:
                try:
                    scratch.execute(q)
                    ordered.append(q)
                except duckdb.Error:
                    put_off.append(q)
            if len(put_off) == len(pending):
                logger.warning(
                    "Could not find a loadable order for %s (%d statement(s) never succeed); "
                    "left as written",
                    path,
                    len(put_off),
                )
                return False
            pending = put_off
    finally:
        scratch.close()
    if ordered == first_pass:
        return False
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(";\n".join(ordered) + ";\n")
    os.replace(tmp, path)
    logger.debug("Reordered %s so that it loads (%d statements)", path, len(ordered))
    return True


def export_database(con, dump_dir: str) -> None:
    """`EXPORT DATABASE` on `con` into `dump_dir`, then `make_loadable`.
    `con` is anything with `execute` — a connection, a cursor, the
    registry's serialized platform connection."""
    os.makedirs(dump_dir, exist_ok=True)
    con.execute(f"EXPORT DATABASE '{sql_literal(dump_dir)}'")
    make_loadable(dump_dir)
