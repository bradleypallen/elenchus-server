"""
backup_schedule.py — make the daily backup, and one after each study
session, happen without anyone pressing a button, and without a cron job
that needs an admin password.

The server process is the only one that can read its own DuckDB files,
so the schedule lives in it: a task started by the lifespan handler
looks every minute at whether a backup is owed and, if one is, runs it.

**The daily one** (`run_kind="scheduled"`). "Owed" is decided from
`backup_runs`, not from a timer:

  * the day's *slot* is the most recent `ELENCHUS_BACKUP_AT` (HH:MM
    UTC, default 09:00; `off` = no schedule) at or before now;
  * a scheduled run that started at or after the slot and did not fail
    settles it;
  * a failed one is retried after `RETRY_AFTER`, at most `MAX_ATTEMPTS`
    times per slot — each failure raises its own alert, so a broken
    backup announces itself a bounded number of times a day rather
    than every minute.

So a server that was down at the scheduled time (a reboot, an upgrade)
backs up when it comes back, and one that restarts ten times in a day
still backs up once. A backup made by hand does not settle the slot:
the scheduled one is the one the retention promise counts on.

The default time is after the American working day and before the
European evening, when a session is least likely; it is only a
preference — a backup dumps each dialectic under that dialectic's own
lock, so it is safe beside a running session.

**The one after a study session** (`run_kind="after_session"`). A day is
a long time to lose: a participant cannot do a session again. Each step
of a session from the end of its task on leaves a row in
`backup_requests` (`pdb.request_backup_after`, where the state changes),
and one is owed while a request is not yet held by a backup that worked
— of any kind (`backup.waiting_since`). It waits `backup.SESSION_SETTLE`
first, so that what the step stores is there. They are at least
`SESSION_GAP` apart, so the first is made about four minutes after the
text was handed in, and the next picks up the questionnaires and whatever
else ended meanwhile. A
failing one is tried `MAX_ATTEMPTS` times for the newest request; after
that the next session's end, or the daily backup, tries again. `off`
turns this off with the schedule.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from . import backup
from .db import get_registry

logger = logging.getLogger(__name__)

# How long after startup the first look happens (migrations and the
# first requests come first), and how often after that.
STARTUP_DELAY_SECONDS = 120.0
CHECK_SECONDS = 60.0

MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=60)
SESSION_GAP = timedelta(minutes=10)


def is_due(con, now: datetime | None = None) -> bool:
    """Whether a scheduled backup should start now."""
    pol = backup.policy()
    if pol.at is None:
        return False
    now = now or backup.now_utc()
    slot = backup.slot_before(now, pol.at)
    attempts = [r for r in backup.recent_runs(con, 50, since=slot) if r["run_kind"] == "scheduled"]
    if any(r["outcome"] != "failed" for r in attempts):
        return False
    if len(attempts) >= MAX_ATTEMPTS:
        return False
    return not attempts or now - attempts[0]["started_raw"] >= RETRY_AFTER


def after_session_due(con, now: datetime | None = None) -> bool:
    """Whether a backup should start now because a study session has
    reached its end, or a step after it, since the last good backup."""
    if backup.policy().at is None:
        return False
    waiting = backup.waiting_since(con)
    if waiting is None:
        return False
    now = now or backup.now_utc()
    oldest_request, newest_request = waiting
    if now - oldest_request < backup.SESSION_SETTLE:
        return False
    runs = [r for r in backup.recent_runs(con, 50) if r["run_kind"] == "after_session"]
    if runs and now - runs[0]["started_raw"] < SESSION_GAP:
        return False
    failed = [r for r in runs if r["outcome"] == "failed" and r["started_raw"] > newest_request]
    return len(failed) < MAX_ATTEMPTS


async def tick(data_dir: str, now: datetime | None = None) -> dict | None:
    """One look: run the backup that is owed, if one is. The daily one
    goes first, because it settles the other too. Returns the run's
    result, or None when nothing was owed or one was already running."""
    con = get_registry().platform_con()
    if is_due(con, now):
        kind = "scheduled"
    elif after_session_due(con, now):
        kind = "after_session"
    else:
        return None
    try:
        return await backup.run(data_dir, run_kind=kind)
    except backup.BackupBusy:
        logger.info("The %s backup is postponed: a backup is already running", kind)
        return None


async def loop(get_data_dir: Callable[[], str]) -> None:
    """Run for the life of the server. Nothing that goes wrong in a
    look may end the loop: the next look is the retry."""
    await asyncio.sleep(STARTUP_DELAY_SECONDS)
    while True:
        try:
            await tick(get_data_dir())
        except Exception:
            logger.exception("The backup scheduler's check failed")
        await asyncio.sleep(CHECK_SECONDS)
