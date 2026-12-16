"""Tests for backup_schedule.py — the daily backup nobody has to press.

"Is today's backup still owed?" is answered from `backup_runs`, so the
answer survives a restart; these tests set the clock and the record and
ask.
"""

import asyncio
import contextlib
import os
import shutil
import tarfile
from datetime import datetime, timedelta

import duckdb
import pytest

# Importing the server initializes the registry on conftest's data dir.
import elenchus.server  # noqa: F401
from elenchus import alerting, backup, backup_crypto, backup_schedule, study_flow
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.migrations.runner import list_migrations

_data_dir = os.environ["ELENCHUS_DATA"]

SLOT = datetime(2027, 3, 10, 9, 0, 0)  # the default: 09:00 UTC


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in ("sessions", "bases", "backup_runs", "backup_requests", "alerts"):
            con.execute(f"DELETE FROM {table}")
    for _name, handle in list(reg._handles.items()):
        with contextlib.suppress(Exception):
            handle.state.base.con.close()
    reg._handles.clear()
    for var in (backup_crypto.KEY_ENV, backup.COPY_ENV, backup.RETENTION_ENV, backup.AT_ENV):
        monkeypatch.delenv(var, raising=False)
    alerting.set_dispatcher_for_tests(None)
    shutil.rmtree(os.path.join(_data_dir, "backups"), ignore_errors=True)
    yield
    shutil.rmtree(os.path.join(_data_dir, "backups"), ignore_errors=True)


def _con():
    return get_registry().platform_con()


def _record(at: datetime, outcome: str = "ok", kind: str = "scheduled") -> None:
    backup.record_run(_con(), {"started_at": at, "run_kind": kind, "outcome": outcome})


class TestIsDue:
    def test_owed_when_nothing_has_run(self):
        assert backup_schedule.is_due(_con(), SLOT + timedelta(minutes=3)) is True

    def test_never_owed_with_the_schedule_off(self, monkeypatch):
        monkeypatch.setenv(backup.AT_ENV, "off")
        assert backup_schedule.is_due(_con(), SLOT + timedelta(minutes=3)) is False

    @pytest.mark.parametrize("outcome", ["ok", "partial"])
    def test_settled_by_a_scheduled_run_that_did_not_fail(self, outcome):
        _record(SLOT + timedelta(minutes=2), outcome)
        assert backup_schedule.is_due(_con(), SLOT + timedelta(hours=5)) is False

    def test_yesterdays_run_does_not_settle_today(self):
        _record(SLOT - timedelta(days=1) + timedelta(minutes=2))
        assert backup_schedule.is_due(_con(), SLOT - timedelta(minutes=1)) is False
        assert backup_schedule.is_due(_con(), SLOT) is True

    def test_a_backup_made_by_hand_does_not_settle_it(self):
        _record(SLOT + timedelta(minutes=2), kind="manual")
        assert backup_schedule.is_due(_con(), SLOT + timedelta(minutes=10)) is True

    def test_a_server_that_was_down_at_the_time_catches_up(self):
        """Nothing ran at 09:00 (a reboot); at 14:20 it is still owed."""
        _record(SLOT - timedelta(days=1) + timedelta(minutes=2))
        assert backup_schedule.is_due(_con(), SLOT + timedelta(hours=5, minutes=20)) is True

    def test_a_failure_is_retried_after_an_hour_and_three_times_at_most(self):
        first = SLOT + timedelta(minutes=2)
        _record(first, "failed")
        assert backup_schedule.is_due(_con(), first + timedelta(minutes=59)) is False
        assert backup_schedule.is_due(_con(), first + timedelta(minutes=60)) is True
        second = first + timedelta(minutes=61)
        _record(second, "failed")
        assert backup_schedule.is_due(_con(), second + timedelta(minutes=30)) is False
        third = second + timedelta(minutes=61)
        _record(third, "failed")
        assert backup_schedule.is_due(_con(), third + timedelta(hours=6)) is False
        # A new day is a new slot.
        assert backup_schedule.is_due(_con(), SLOT + timedelta(days=1, minutes=1)) is True

    def test_a_retry_that_works_settles_it(self):
        _record(SLOT + timedelta(minutes=2), "failed")
        _record(SLOT + timedelta(minutes=70), "ok")
        assert backup_schedule.is_due(_con(), SLOT + timedelta(hours=6)) is False

    def test_another_time_of_day(self, monkeypatch):
        monkeypatch.setenv(backup.AT_ENV, "23:30")
        _record(datetime(2027, 3, 9, 23, 31))
        assert backup_schedule.is_due(_con(), datetime(2027, 3, 10, 23, 29)) is False
        assert backup_schedule.is_due(_con(), datetime(2027, 3, 10, 23, 30)) is True


class TestTick:
    def test_runs_the_backup_once_and_records_it_as_scheduled(self):
        res = asyncio.run(backup_schedule.tick(_data_dir))
        assert res["outcome"] == "ok" and os.path.exists(res["archive"])
        (row,) = backup.recent_runs(_con(), 10)
        assert (row["run_kind"], row["actor_id"], row["outcome"]) == ("scheduled", None, "ok")
        assert asyncio.run(backup_schedule.tick(_data_dir)) is None
        assert len(backup.recent_runs(_con(), 10)) == 1

    def test_a_failing_backup_alerts_and_is_not_retried_at_once(self, monkeypatch):
        monkeypatch.setenv(backup_crypto.KEY_ENV, "too-short")
        res = asyncio.run(backup_schedule.tick(_data_dir))
        assert res["outcome"] == "failed"
        assert [a["category"] for a in alerting.list_alerts(_con())] == ["backup.failed"]
        assert "scheduled backup failed" in alerting.list_alerts(_con())[0]["subject"]
        assert asyncio.run(backup_schedule.tick(_data_dir)) is None

    def test_stands_aside_while_another_backup_runs(self):
        assert backup._RUN_LOCK.acquire(blocking=False)
        try:
            assert asyncio.run(backup_schedule.tick(_data_dir)) is None
        finally:
            backup._RUN_LOCK.release()
        assert backup.recent_runs(_con(), 10) == []


class TestLoop:
    def _drive(self, monkeypatch, ticks):
        """Run the loop with sleeps that return at once; stop it after
        `ticks` looks. Returns the sleeps it asked for."""
        slept: list[float] = []
        seen = {"n": 0}
        real_tick = backup_schedule.tick

        async def fake_sleep(seconds):
            slept.append(seconds)
            if seen["n"] >= ticks:
                raise asyncio.CancelledError

        async def counting_tick(data_dir, now=None):
            seen["n"] += 1
            if seen["n"] == 1 and ticks > 1:
                raise RuntimeError("the platform DB hiccuped")
            return await real_tick(data_dir, now)

        monkeypatch.setattr(backup_schedule.asyncio, "sleep", fake_sleep)
        monkeypatch.setattr(backup_schedule, "tick", counting_tick)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(backup_schedule.loop(lambda: _data_dir))
        return slept

    def test_waits_after_startup_then_looks_every_minute(self, monkeypatch):
        slept = self._drive(monkeypatch, ticks=1)
        assert slept == [backup_schedule.STARTUP_DELAY_SECONDS, backup_schedule.CHECK_SECONDS]
        assert len(backup.recent_runs(_con(), 10)) == 1

    def test_one_bad_look_does_not_end_the_schedule(self, monkeypatch, caplog):
        with caplog.at_level("ERROR", logger="elenchus.backup_schedule"):
            self._drive(monkeypatch, ticks=2)
        assert "scheduler's check failed" in caplog.text
        assert len(backup.recent_runs(_con(), 10)) == 1, "the second look made the backup"


# ── After a study session ────────────────────────────────────────────

END = datetime(2027, 3, 10, 18, 0, 0)  # a session's task ends
M = timedelta(minutes=1)


def _ask(at: datetime, session_id: int = 1, state: str = "post_session") -> None:
    _con().execute(
        "INSERT INTO backup_requests (session_id, state, requested_at_utc) VALUES (?, ?, ?)",
        [session_id, state, at],
    )


def _session(state: str) -> int:
    con = _con()
    actor = pdb.create_actor(
        con, kind="participant", email=None, display_name="P", password_hash=None
    )
    return pdb.create_study_session(
        con, actor_id=actor, study_token=f"tok-{actor}", condition="elenchus", initial_state=state
    )


def _requests() -> list[tuple]:
    return _con().execute("SELECT session_id, state FROM backup_requests ORDER BY id").fetchall()


class TestWhatAsksForOne:
    def test_every_step_from_the_end_of_the_task_on_and_none_before(self):
        s = _session("briefing")
        for state in ("tutorial", "active"):
            assert pdb.advance_session_state(_con(), s, state)
        assert _requests() == []
        for state in ("post_session", "surveyed", "complete"):
            assert pdb.advance_session_state(_con(), s, state)
        assert _requests() == [(s, "post_session"), (s, "surveyed"), (s, "complete")]

    def test_a_session_closed_as_interrupted_asks_too(self):
        s = _session("active")
        assert pdb.advance_session_state(_con(), s, "interrupted")
        assert _requests() == [(s, "interrupted")]

    def test_a_refused_step_asks_for_nothing(self):
        s = _session("briefing")
        assert pdb.advance_session_state(_con(), s, "complete") is None
        assert _requests() == []

    def test_every_state_after_the_task_is_covered(self):
        """A new state after `active` must be added to the list."""
        after, todo = set(), [study_flow.SessionState.ACTIVE]
        while todo:
            for nxt in study_flow.ALLOWED_TRANSITIONS.get(todo.pop(), ()):
                if nxt not in after:
                    after.add(nxt)
                    todo.append(nxt)
        assert {str(s) for s in after} == set(pdb.BACKUP_AFTER_STATES)

    def test_a_fault_never_costs_the_session_its_step(self, caplog):
        class Broken:
            def __init__(self, con):
                self.con = con

            def execute(self, sql, *args):
                if "backup_requests" in sql:
                    raise RuntimeError("no such table")
                return self.con.execute(sql, *args)

        s = _session("active")
        with caplog.at_level("ERROR"):
            row = pdb.advance_session_state(Broken(_con()), s, "post_session")
        assert row["state"] == "post_session"
        assert "Could not ask for a backup" in caplog.text


class TestAfterSessionDue:
    due = staticmethod(lambda at: backup_schedule.after_session_due(_con(), at))

    def test_not_without_a_session(self):
        _record(END - 60 * M)
        assert self.due(END) is False

    def test_waits_until_everything_is_stored_then_is_owed(self):
        _record(END - 60 * M)
        _ask(END)
        assert self.due(END + 2 * M) is False
        assert self.due(END + 3 * M) is True

    def test_owed_on_a_server_that_has_never_made_a_backup(self):
        _ask(END)
        assert self.due(END + 3 * M) is True

    @pytest.mark.parametrize("kind", ["after_session", "scheduled", "manual"])
    @pytest.mark.parametrize("outcome", ["ok", "partial"])
    def test_any_later_backup_that_worked_settles_it(self, kind, outcome):
        _ask(END)
        _record(END + 3 * M, outcome, kind)
        assert self.due(END + 60 * M) is False

    def test_a_backup_begun_too_soon_after_does_not_settle_it(self):
        """A task ended by the clock stores its text after the state
        has changed, when the turn in progress is over."""
        _ask(END)
        _record(END + 1 * M, kind="manual")
        assert self.due(END + 4 * M) is True

    def test_steps_close_together_share_one(self):
        _ask(END)
        _record(END + 3 * M, kind="after_session")
        _ask(END + 6 * M, state="surveyed")
        _ask(END + 7 * M, state="complete")
        assert self.due(END + 12 * M) is False, "ten minutes apart"
        assert self.due(END + 13 * M) is True
        _record(END + 13 * M, kind="after_session")
        assert self.due(END + 90 * M) is False

    def test_a_failure_is_tried_three_times_and_again_for_the_next_session(self):
        _ask(END)
        for n in range(3):
            at = END + (3 + 10 * n) * M
            assert self.due(at) is True
            _record(at, "failed", "after_session")
            assert self.due(at + 9 * M) is False
        assert self.due(END + 300 * M) is False
        _ask(END + 301 * M, session_id=2)
        assert self.due(END + 304 * M) is True

    def test_off_turns_it_off_with_the_schedule(self, monkeypatch):
        _ask(END)
        monkeypatch.setenv(backup.AT_ENV, "off")
        assert self.due(END + 30 * M) is False


class TestAfterSessionTick:
    def test_made_once_recorded_as_such_and_holds_the_session(self, monkeypatch):
        _record(backup.now_utc())  # today's daily one is done
        s = _session("active")
        assert pdb.advance_session_state(_con(), s, "post_session")
        assert asyncio.run(backup_schedule.tick(_data_dir)) is None, "not at once"
        # Four minutes on: move the past back rather than the clock.
        _con().execute("UPDATE backup_runs SET started_at = started_at - INTERVAL 4 MINUTE")
        _con().execute(
            "UPDATE backup_requests SET requested_at_utc = requested_at_utc - INTERVAL 4 MINUTE"
        )
        monkeypatch.setattr(backup_schedule, "is_due", lambda con, now=None: False)
        res = asyncio.run(backup_schedule.tick(_data_dir))
        assert res["outcome"] == "ok"
        newest = backup.recent_runs(_con(), 1)[0]
        assert (newest["run_kind"], newest["actor_id"]) == ("after_session", None)
        with tarfile.open(res["archive"]) as tar:
            names = [n for n in tar.getnames() if "sessions" in n and n.endswith(".csv")]
            text = b"".join(tar.extractfile(n).read() for n in names).decode()
        assert f"tok-{pdb.find_study_session(_con(), s)['actor_id']}" in text
        assert asyncio.run(backup_schedule.tick(_data_dir)) is None, "once"

    def test_the_daily_one_goes_first_and_settles_both(self):
        _ask(backup.now_utc() - 5 * M)
        res = asyncio.run(backup_schedule.tick(_data_dir))
        assert res["run_kind"] == "scheduled"
        assert asyncio.run(backup_schedule.tick(_data_dir)) is None

    def test_its_failure_says_which_backup_it_was(self, monkeypatch):
        _ask(backup.now_utc() - 5 * M)
        monkeypatch.setenv(backup_crypto.KEY_ENV, "too-short")
        monkeypatch.setattr(backup_schedule, "is_due", lambda con, now=None: False)
        assert asyncio.run(backup_schedule.tick(_data_dir))["outcome"] == "failed"
        assert "after a study session failed" in alerting.list_alerts(_con())[0]["subject"]


class TestStatusAfterSessions:
    def test_waiting_then_overdue_then_settled(self):
        _record(END.replace(hour=9, minute=1))
        st = backup.status(_data_dir, _con(), now=END)["schedule"]
        assert (st["session_waiting"], st["session_overdue"]) == (False, False)
        _ask(END)
        st = backup.status(_data_dir, _con(), now=END + 5 * M)["schedule"]
        assert (st["session_waiting"], st["session_overdue"]) == (True, False)
        st = backup.status(_data_dir, _con(), now=END + 50 * M)["schedule"]
        assert (st["session_waiting"], st["session_overdue"]) == (False, True)
        _record(END + 51 * M, kind="manual")
        st = backup.status(_data_dir, _con(), now=END + 52 * M)["schedule"]
        assert (st["session_waiting"], st["session_overdue"]) == (False, False)

    def test_a_server_that_was_down_is_given_time(self):
        _record(END.replace(hour=9, minute=1))
        _ask(END)
        up = END + 120 * M
        st = backup.status(_data_dir, _con(), now=up + 10 * M, up_since=up)["schedule"]
        assert (st["session_waiting"], st["session_overdue"]) == (True, False)


class TestTheWideningKeepsTheRecord:
    def test_runs_made_before_it_survive_with_their_ids(self, tmp_path):
        con = duckdb.connect(str(tmp_path / "p.duckdb"))
        for version, path in list_migrations("platform"):
            if version <= 40:
                con.execute(path.read_text(encoding="utf-8"))
        con.execute(
            "INSERT INTO backup_runs (started_at, run_kind, outcome, archive) VALUES "
            "(TIMESTAMP '2026-12-15 20:43:42', 'scheduled', 'ok', 'a.tar.gz'), "
            "(TIMESTAMP '2026-12-15 21:28:41', 'manual', 'ok', 'b.tar.gz.enc')"
        )
        (path,) = [p for v, p in list_migrations("platform") if v == 41]
        con.execute("BEGIN")
        con.execute(path.read_text(encoding="utf-8"))
        con.execute("COMMIT")
        con.execute(
            "INSERT INTO backup_runs (started_at, run_kind, outcome) "
            "VALUES (TIMESTAMP '2026-12-16 09:00:00', 'after_session', 'ok')"
        )
        rows = con.execute("SELECT id, run_kind, archive FROM backup_runs ORDER BY id").fetchall()
        assert rows == [
            (1, "scheduled", "a.tar.gz"),
            (2, "manual", "b.tar.gz.enc"),
            (3, "after_session", None),
        ]
        con.close()
