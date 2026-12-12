"""One call at a time on a connection that request threads share.

A dialectic has one DuckDB connection and FastAPI answers on a pool of
threads. On DuckDB 1.x two requests meeting on it read each other's
rows now and then; on DuckDB 2 the second is refused every time
(`ResourceInUseException`). The suite sends one request at a time, so
neither showed until the routes were driven from several threads — one
request in three failed on 2.0.1 with two tabs polling one dialectic.
These tests drive a connection, and a dialectic, from several threads.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import duckdb
import pytest

from elenchus.db import registry
from elenchus.dialectical_state import DialecticalState
from elenchus.material_base import MaterialBase
from elenchus.serialized_connection import BufferedResult, SerializedConnection, serialized


def _con() -> SerializedConnection:
    con = serialized(duckdb.connect(":memory:"))
    con.execute("CREATE TABLE t (i INTEGER PRIMARY KEY, s VARCHAR)")
    con.execute("INSERT INTO t SELECT i, 'row ' || i FROM range(2000) r(i)")
    return con


class TestBufferedResult:
    def test_it_reads_like_a_result(self):
        r = BufferedResult([(1,), (2,), (3,), (4,)], description=[("i",)])
        assert r.fetchone() == (1,)
        assert r.fetchmany(2) == [(2,), (3,)]
        assert r.fetchall() == [(4,)]
        assert r.fetchone() is None and r.fetchall() == [] and r.fetchmany(5) == []
        assert r.description == [("i",)]

    def test_it_can_be_iterated(self):
        assert list(BufferedResult([(1,), (2,)])) == [(1,), (2,)]


class TestTheWrapper:
    def test_a_query_comes_back_with_its_rows_and_columns(self):
        r = _con().execute("SELECT i, s FROM t WHERE i < ? ORDER BY i", [2])
        assert [d[0] for d in r.description] == ["i", "s"]
        assert r.fetchall() == [(0, "row 0"), (1, "row 1")]

    @pytest.mark.parametrize(
        "sql",
        [
            "CREATE TABLE u (x INTEGER)",
            "CREATE VIEW v AS SELECT * FROM t",
            "ALTER TABLE t ADD COLUMN k INTEGER DEFAULT 0",
            "BEGIN",
            "CHECKPOINT",
            "SET threads = 2",
            "CREATE TABLE a (x INTEGER); CREATE TABLE b (y INTEGER)",
        ],
    )
    def test_a_statement_with_nothing_to_return_returns_nothing(self, sql):
        """Every `execute` is followed by a fetch under the lock, so a
        statement with no rows must not turn into an error."""
        assert _con().execute(sql).fetchall() == []

    def test_a_change_reports_its_count(self):
        con = _con()
        assert con.execute("DELETE FROM t WHERE i < 10").fetchone() == (10,)
        assert con.execute("INSERT INTO t VALUES (-1, 'x') RETURNING i").fetchall() == [(-1,)]

    def test_an_error_is_raised_and_the_connection_goes_on(self):
        con = _con()
        with pytest.raises(duckdb.Error):
            con.execute("SELECT * FROM no_such_table")
        with pytest.raises(duckdb.Error):
            con.execute("INSERT INTO t VALUES (0, 'again')")  # the key exists
        assert con.execute("SELECT count(*) FROM t").fetchone() == (2000,)

    def test_many_rows_at_once(self):
        con = _con()
        con.executemany("INSERT INTO t VALUES (?, ?)", [(5000, "a"), (5001, "b")])
        assert con.execute("SELECT count(*) FROM t WHERE i >= 5000").fetchone() == (2,)

    def test_wrapping_twice_is_wrapping_once(self):
        con = _con()
        assert serialized(con) is con
        assert isinstance(con.lock, type(threading.RLock()))

    def test_a_cursor_is_a_connection_of_its_own(self):
        """What a dump uses beside live traffic: it sees what is
        committed, not a transaction open on the shared connection."""
        con = _con()
        con.execute("BEGIN")
        con.execute("DELETE FROM t")
        cur = con.cursor()
        try:
            assert cur.execute("SELECT count(*) FROM t").fetchone() == (2000,)
        finally:
            cur.close()
        con.execute("ROLLBACK")
        assert con.execute("SELECT count(*) FROM t").fetchone() == (2000,)

    def test_closing(self):
        con = _con()
        con.close()
        with pytest.raises(duckdb.Error):
            con.execute("SELECT 1")

    def test_the_registry_uses_the_same_class_for_the_platform(self):
        assert registry._SerializedConnection is SerializedConnection
        assert registry._BufferedResult is BufferedResult


class TestSeveralThreadsOneConnection:
    def test_every_reader_gets_its_own_answer(self):
        """Six readers and a writer, started together, a fixed number of
        calls each. On a bare connection this is another thread's rows
        or an error on DuckDB 1.x, and a refusal on DuckDB 2.

        A number of calls, not a stretch of time: the lock is not a
        fair one — a thread in a tight loop can keep the others waiting
        — so how many calls each thread gets in within a second says
        nothing about whether the answers were right. (The first version
        of this test asked for fifty reads in a second and a half, and
        failed one run in forty with every answer correct.)"""
        con = _con()
        calls = 400
        start = threading.Barrier(7)
        failures: list[str] = []

        def reader(k: int) -> int:
            start.wait()
            for n in range(calls):
                tag = k * 1000 + n
                try:
                    row = con.execute(
                        "SELECT count(*), ? FROM t WHERE i % 7 = ?", [tag, k]
                    ).fetchone()
                except Exception as e:  # the point of the test
                    failures.append(f"{type(e).__name__}: {e}")
                    return n
                if row is None or row[1] != tag:
                    failures.append(f"reader {k} was handed {row!r}")
                    return n
            return calls

        def writer(_: int) -> int:
            start.wait()
            for n in range(calls):
                try:
                    con.execute("INSERT INTO t VALUES (?, 'w')", [10_000 + n])
                except Exception as e:
                    failures.append(f"{type(e).__name__}: {e}")
                    return n
            return calls

        with ThreadPoolExecutor(max_workers=7) as ex:
            reads = [ex.submit(reader, k) for k in range(6)]
            writes = ex.submit(writer, 0)
            done = [f.result() for f in reads], writes.result()
        assert failures == []
        assert done == ([calls] * 6, calls)
        assert con.execute("SELECT count(*) FROM t WHERE s = 'w'").fetchone() == (calls,)


class TestEveryDialecticIsSerialized:
    def test_however_a_base_is_made(self, tmp_path):
        path = str(tmp_path / "one.duckdb")
        made = MaterialBase.create(path, "one")
        assert isinstance(made.con, SerializedConnection)
        made.con.close()
        assert isinstance(MaterialBase.open(path).con, SerializedConnection)
        assert isinstance(MaterialBase.in_memory("two").con, SerializedConnection)
        # and one built around a bare connection is no exception
        bare = duckdb.connect(":memory:")
        assert isinstance(MaterialBase(bare, "three").con, SerializedConnection)
        assert isinstance(DialecticalState.in_memory("four").base.con, SerializedConnection)

    def test_reading_a_dialectic_while_it_changes(self, tmp_path):
        """What two browser tabs on one dialectic do: read the whole
        state again and again while propositions are retracted."""
        state = DialecticalState.create(str(tmp_path / "tides.duckdb"), "Kinds of tides")
        total = 40
        for i in range(total):
            state.commit(f"Proposition number {i} about tides.")
        state.add_conversation("user", "A first message.")
        stop = time.monotonic() + 1.5
        failures: list[str] = []

        def reader(_: int) -> int:
            n = 0
            while time.monotonic() < stop:
                try:
                    seen = state.to_dict()
                    talk = state.get_conversation()
                except Exception as e:
                    failures.append(f"{type(e).__name__}: {e}")
                    return n
                if not 0 <= len(seen["commitments"]) <= total or len(talk) != 1:
                    failures.append(
                        f"{len(seen['commitments'])} commitments, {len(talk)} messages"
                    )
                    return n
                n += 1
            return n

        def writer(_: int) -> int:
            for i in range(total):
                try:
                    state.retract_prop(f"Proposition number {i} about tides.")
                except Exception as e:
                    failures.append(f"{type(e).__name__}: {e}")
                    return i
            return total

        with ThreadPoolExecutor(max_workers=5) as ex:
            reads = [ex.submit(reader, k) for k in range(4)]
            wrote = ex.submit(writer, 0).result()
            read = [f.result() for f in reads]
        assert failures == []
        assert wrote == total and sum(read) > 20
        assert state.to_dict()["commitments"] == []


class TestOpeningABaseOnce:
    """Several requests for a dialectic that is not open yet — a page
    load right after a restart. Each thread used to open the file for
    itself, and opening drops and recreates the id sequences: the
    openings collided, a 500 for the requests that lost."""

    def test_many_threads_one_cold_base(self, tmp_path, monkeypatch):
        reg = registry.DBRegistry(str(tmp_path))
        try:
            path = reg.db_path("tides")
            state = DialecticalState.create(path, "tides")
            for i in range(5):
                state.commit(f"Proposition number {i} about tides.")
            state.base.con.close()

            opened: list[str] = []
            real_open = DialecticalState.open

            def counting_open(p):
                opened.append(p)
                time.sleep(0.05)  # long enough for every thread to arrive
                return real_open(p)

            monkeypatch.setattr(DialecticalState, "open", staticmethod(counting_open))
            start = threading.Barrier(12)

            def ask(_: int):
                start.wait()
                return reg.get("tides")

            with ThreadPoolExecutor(max_workers=12) as ex:
                states = list(ex.map(ask, range(12)))
            assert len(opened) == 1
            assert all(s is states[0] for s in states)
            assert len(states[0].to_dict()["commitments"]) == 5
        finally:
            reg.close_all()

    def test_a_failed_opening_does_not_block_the_next(self, tmp_path):
        reg = registry.DBRegistry(str(tmp_path))
        try:
            with pytest.raises(FileNotFoundError):
                reg.get("not-there")
            path = reg.db_path("not-there")
            DialecticalState.create(path, "not-there").base.con.close()
            assert reg.get("not-there").to_dict()["commitments"] == []
        finally:
            reg.close_all()
