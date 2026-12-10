"""
backup_schedule.py — make the daily backup happen without anyone
pressing a button, and without a cron job that needs an admin password.

The server process is the only one that can read its own DuckDB files,
so the schedule lives in it: a task started by the lifespan handler
looks every few minutes at whether today's backup is still owed and, if
it is, runs `backup.run(run_kind="scheduled")`.

"Owed" is decided from `backup_runs`, not from a timer:

  * the day's *slot* is the most recent `ELENCHUS_BACKUP_AT` (HH:MM
    UTC, default 09:00; `off` = no schedule) at or before now;
  * a scheduled run that started at or after the slot and did not fail
    settles it;
  * a failed one is retried after `RETRY_AFTER`, at most `MAX_ATTEMPTS`
    times per slot — each failure raises its own alert, so a broken
    backup announces itself a bounded number of times a day rather
    than every five minutes.

So a server that was down at the scheduled time (a reboot, an upgrade)
backs up when it comes back, and one that restarts ten times in a day
still backs up once. A backup made by hand does not settle the slot:
the scheduled one is the one the retention promise counts on.

The default time is after the American working day and before the
European evening, when a session is least likely; it is only a
preference — a backup dumps each dialectic under that dialectic's own
lock, so it is safe beside a running session.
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
CHECK_SECONDS = 300.0

MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=60)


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


async def tick(data_dir: str, now: datetime | None = None) -> dict | None:
    """One look: run the scheduled backup if it is owed. Returns the
    run's result, or None when nothing was owed or one was already
    running."""
    if not is_due(get_registry().platform_con(), now):
        return None
    try:
        return await backup.run(data_dir, run_kind="scheduled")
    except backup.BackupBusy:
        logger.info("Scheduled backup postponed: a backup is already running")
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
