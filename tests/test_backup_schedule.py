"""Tests for backup_schedule.py — the daily backup nobody has to press.

"Is today's backup still owed?" is answered from `backup_runs`, so the
answer survives a restart; these tests set the clock and the record and
ask.
"""

import asyncio
import contextlib
import os
import shutil
from datetime import datetime, timedelta

import pytest

# Importing the server initializes the registry on conftest's data dir.
import elenchus.server  # noqa: F401
from elenchus import alerting, backup, backup_crypto, backup_schedule
from elenchus.db import get_registry

_data_dir = os.environ["ELENCHUS_DATA"]

SLOT = datetime(2027, 3, 10, 9, 0, 0)  # the default: 09:00 UTC


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in ("sessions", "bases", "backup_runs", "alerts"):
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

    def test_waits_after_startup_then_looks_every_few_minutes(self, monkeypatch):
        slept = self._drive(monkeypatch, ticks=1)
        assert slept == [backup_schedule.STARTUP_DELAY_SECONDS, backup_schedule.CHECK_SECONDS]
        assert len(backup.recent_runs(_con(), 10)) == 1

    def test_one_bad_look_does_not_end_the_schedule(self, monkeypatch, caplog):
        with caplog.at_level("ERROR", logger="elenchus.backup_schedule"):
            self._drive(monkeypatch, ticks=2)
        assert "scheduler's check failed" in caplog.text
        assert len(backup.recent_runs(_con(), 10)) == 1, "the second look made the backup"
