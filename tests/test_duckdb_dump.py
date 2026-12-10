"""Tests for duckdb_dump.py — a dump has to load again.

DuckDB writes a dump's views in alphabetical order. Our per-base
schema has `base_sequents` defined on `current_assessments`, so the
dump as DuckDB writes it cannot be imported. Nothing noticed until a
restore was first tried.
"""

import os

import duckdb
import pytest

from elenchus import duckdb_dump
from elenchus.dialectical_state import DialecticalState


def _state(tmp_path) -> DialecticalState:
    state = DialecticalState.create(str(tmp_path / "live.duckdb"), "Kinds of tides")
    state.commit("Tides are periodic.")
    state.deny("A spring tide is seasonal.")
    return state


def _import(dump_dir, db_path):
    con = duckdb.connect(str(db_path))
    con.execute(f"IMPORT DATABASE '{duckdb_dump.sql_literal(str(dump_dir))}'")
    return con


def test_a_dump_of_a_dialectic_loads_with_stock_duckdb(tmp_path):
    state = _state(tmp_path)
    duckdb_dump.export_database(state.base.con, str(tmp_path / "dump"))
    before = state.to_dict()
    state.base.con.close()
    con = _import(tmp_path / "dump", tmp_path / "back.duckdb")
    try:
        assert con.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 2
        # Both views are there, and the one built on the other answers.
        assert con.execute("SELECT COUNT(*) FROM current_assessments").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM base_sequents").fetchone()[0] == 0
    finally:
        con.close()
    again = DialecticalState.open(str(tmp_path / "back.duckdb"))
    try:
        assert again.to_dict() == before
    finally:
        again.base.con.close()


def test_what_duckdb_writes_is_repaired_without_changing_what_it_says(tmp_path):
    state = _state(tmp_path)
    raw = tmp_path / "raw"
    state.base.con.execute(f"EXPORT DATABASE '{raw}'")
    state.base.con.close()
    schema = raw / "schema.sql"
    scratch = duckdb.connect(":memory:")
    written = sorted(
        s.query.strip().rstrip(";").strip() for s in scratch.extract_statements(schema.read_text())
    )
    scratch.close()
    data_before = {p.name: p.read_bytes() for p in raw.iterdir() if p.name != "schema.sql"}

    duckdb_dump.make_loadable(str(raw))

    scratch = duckdb.connect(":memory:")
    now = [
        s.query.strip().rstrip(";").strip() for s in scratch.extract_statements(schema.read_text())
    ]
    scratch.close()
    assert sorted(now) == written, "the same statements, in another order"
    assert now.index(next(q for q in now if "VIEW current_assessments" in q)) < now.index(
        next(q for q in now if "VIEW base_sequents" in q)
    )
    assert {p.name: p.read_bytes() for p in raw.iterdir() if p.name != "schema.sql"} == data_before
    _import(raw, tmp_path / "back.duckdb").close()


def test_a_dump_that_already_loads_is_left_byte_for_byte(tmp_path):
    con = duckdb.connect(str(tmp_path / "a.duckdb"))
    con.execute("CREATE TABLE t (k INTEGER PRIMARY KEY, v VARCHAR)")
    con.execute("INSERT INTO t VALUES (1, 'x')")
    con.execute("CREATE VIEW a_view AS SELECT * FROM t")
    con.execute(f"EXPORT DATABASE '{tmp_path / 'dump'}'")
    con.close()
    schema = tmp_path / "dump" / "schema.sql"
    before = schema.read_bytes()
    assert duckdb_dump.make_loadable(str(tmp_path / "dump")) is False
    assert schema.read_bytes() == before
    assert sorted(os.listdir(tmp_path / "dump")) == ["load.sql", "schema.sql", "t.csv"]


def test_a_chain_of_views_is_ordered_however_deep(tmp_path):
    con = duckdb.connect(str(tmp_path / "a.duckdb"))
    con.execute("CREATE TABLE zz (k INTEGER)")
    con.execute("CREATE VIEW c AS SELECT * FROM zz")
    con.execute("CREATE VIEW b AS SELECT * FROM c")
    con.execute("CREATE VIEW a AS SELECT * FROM b")
    con.execute(f"EXPORT DATABASE '{tmp_path / 'dump'}'")
    con.close()
    with pytest.raises(duckdb.Error):
        _import(tmp_path / "dump", tmp_path / "fails.duckdb")
    assert duckdb_dump.make_loadable(str(tmp_path / "dump")) is True
    back = _import(tmp_path / "dump", tmp_path / "back.duckdb")
    assert back.execute("SELECT COUNT(*) FROM a").fetchone()[0] == 0
    back.close()


def test_a_schema_with_no_working_order_is_left_alone(tmp_path, caplog):
    dump = tmp_path / "dump"
    dump.mkdir()
    text = "CREATE TABLE t (k INTEGER);\nCREATE VIEW v AS SELECT * FROM no_such_table;\n"
    (dump / "schema.sql").write_text(text)
    with caplog.at_level("WARNING", logger="elenchus.duckdb_dump"):
        assert duckdb_dump.make_loadable(str(dump)) is False
    assert (dump / "schema.sql").read_text() == text
    assert "left as written" in caplog.text


def test_a_path_with_a_quote_in_it(tmp_path):
    odd = tmp_path / "it's here"
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t (k INTEGER)")
    duckdb_dump.export_database(con, str(odd))
    con.close()
    _import(odd, tmp_path / "back.duckdb").close()
