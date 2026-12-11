"""
session_clock.py — pausing a study session's task clock, and giving back
time that was lost.

The main task ends by the clock (the hard stop, `server._end_task_by_timeout`).
The session protocol the administrator works from has two rules that a
clock which only runs cannot honour:

- **A participant may pause at any time.** "Pause the clock. Resume when
  they are ready. Log the length of the pause."
- **Time lost to a failure is given back**, when less than half the
  session was lost: "continue and extend by the time lost" — logged as a
  protocol deviation, with its length and cause. A longer loss ends the
  session instead.

Both are rows in `session_clock_adjustments` (platform migration `0030`):

    kind = 'pause'      started_at_utc … ended_at_utc, `seconds` set when
                        the clock is resumed. A row with no end is the
                        pause in force; a session has at most one.
    kind = 'time_lost'  `seconds` given back, the cause in `reason`, and
                        `deviation_id` — the protocol deviation written in
                        the same transaction, so time is never given back
                        without one.

**Time on the task** is the time since the task began, less the pauses
(the one in force counted up to now), less the time given back:
`effective_elapsed`. Everything that asks whether the time is up asks
through it, and while a pause is in force the time is never up — which
is also what lets an administrator stop the clock on a session that a
failure has carried past its limit, give the time back, and resume.

Only the administrator pauses (a researcher or admin, from the Study
tab): a pause is a break in the session, not extra thinking time, and
the participant asks for it on the call. While the clock is paused the
task takes no turn and cannot be finished; a draft that was still on its
way is saved, so nothing typed is lost.

The module reads and writes the platform database only; callers hold the
platform lock. Rows are never deleted, and a pause row is updated once,
when it ends. Timestamps are explicit naive UTC — pauses are measured
with this module's clock at both ends, so they can be subtracted from
the database's own figure for the time since the task began.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from .db import platform as pdb

logger = logging.getLogger(__name__)

KIND_PAUSE = "pause"
KIND_TIME_LOST = "time_lost"

# What time given back is logged as: the two kinds of deviation the
# protocol extends a session for.
TIME_LOST_KINDS = ("technical_failure", "interruption")

REASON_MAX_CHARS = 500
# Time is only given back for a stated cause.
CAUSE_MIN_CHARS = 10

_COLUMNS = (
    "a.id, a.session_id, a.kind, a.started_at_utc, a.ended_at_utc, a.seconds, a.reason, "
    "a.started_by, a.ended_by, a.deviation_id"
)


class ClockError(ValueError):
    """A request the clock refuses, with a sentence for the person at the
    screen (the routes answer 422)."""


class ClockConflict(Exception):
    """The clock is not in a state the request fits (409). `code` is for
    the page; the message is for the person."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def now_utc() -> datetime:
    """Naive UTC, as every `*_at_utc` in this table is."""
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(ts: datetime | None) -> str | None:
    return ts.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z") if ts else None


def _row(row) -> dict:
    return {
        "id": row[0],
        "session_id": row[1],
        "kind": row[2],
        "started_at_utc": row[3],
        "ended_at_utc": row[4],
        "seconds": row[5],
        "reason": row[6],
        "started_by": row[7],
        "ended_by": row[8],
        "deviation_id": row[9],
    }


def list_for_session(con, session_id: int) -> list[dict]:
    """A session's pauses and time given back, oldest first — the record
    as stored (what the export takes)."""
    rows = con.execute(
        f"SELECT {_COLUMNS} FROM session_clock_adjustments a WHERE a.session_id = ? ORDER BY a.id",
        [session_id],
    ).fetchall()
    return [_row(r) for r in rows]


def describe(con, session_id: int, *, now: datetime | None = None) -> list[dict]:
    """The same rows for the administrator's screen: times as UTC strings,
    the names of who paused and resumed, and the length so far of a
    pause that is still in force."""
    at = now or now_utc()
    rows = con.execute(
        f"SELECT {_COLUMNS}, s.display_name, e.display_name "
        "FROM session_clock_adjustments a "
        "LEFT JOIN actors s ON s.id = a.started_by "
        "LEFT JOIN actors e ON e.id = a.ended_by "
        "WHERE a.session_id = ? ORDER BY a.id",
        [session_id],
    ).fetchall()
    out = []
    for r in rows:
        item = _row(r)
        running = item["kind"] == KIND_PAUSE and item["ended_at_utc"] is None
        out.append(
            {
                "id": item["id"],
                "kind": item["kind"],
                "running": running,
                "started_at_utc": _iso(item["started_at_utc"]),
                "ended_at_utc": _iso(item["ended_at_utc"]),
                "seconds": _seconds_between(item["started_at_utc"], at)
                if running
                else int(item["seconds"] or 0),
                "reason": item["reason"],
                "started_by": r[10] or "",
                "ended_by": r[11] or "",
            }
        )
    return out


def running_pause(con, session_id: int) -> dict | None:
    row = con.execute(
        f"SELECT {_COLUMNS} FROM session_clock_adjustments a "
        "WHERE a.session_id = ? AND a.kind = ? AND a.ended_at_utc IS NULL ORDER BY a.id LIMIT 1",
        [session_id, KIND_PAUSE],
    ).fetchone()
    return _row(row) if row else None


def _seconds_between(start: datetime, end: datetime) -> int:
    return max(0, int((end - start).total_seconds()))


def totals(con, session_id: int, *, now: datetime | None = None) -> dict:
    """What the clock has had taken off it: `paused` (a pause is in
    force) and `paused_since`, `paused_seconds` (ended pauses plus the
    one in force, up to now), `pause_count`, and
    `time_given_back_seconds`."""
    at = now or now_utc()
    paused_seconds = 0
    given_back = 0
    pause_count = 0
    since: datetime | None = None
    for item in list_for_session(con, session_id):
        if item["kind"] == KIND_TIME_LOST:
            given_back += int(item["seconds"] or 0)
            continue
        pause_count += 1
        if item["ended_at_utc"] is None:
            since = item["started_at_utc"]
            paused_seconds += _seconds_between(item["started_at_utc"], at)
        else:
            paused_seconds += int(item["seconds"] or 0)
    return {
        "paused": since is not None,
        "paused_since": _iso(since),
        "paused_seconds": paused_seconds,
        "pause_count": pause_count,
        "time_given_back_seconds": given_back,
    }


def effective_elapsed(raw_seconds: int | None, clock_totals: dict) -> int | None:
    """Time on the task: the time since the task began, less the pauses,
    less the time given back. Never negative."""
    if raw_seconds is None:
        return None
    return max(
        0,
        int(raw_seconds)
        - int(clock_totals["paused_seconds"])
        - int(clock_totals["time_given_back_seconds"]),
    )


def validate_reason(reason: str | None) -> str:
    """A pause's note: optional, short. A participant need not say why
    they want a break."""
    text = " ".join((reason or "").split())
    if len(text) > REASON_MAX_CHARS:
        raise ClockError(f"Keep the note under {REASON_MAX_CHARS} characters.")
    return text


def validate_cause(reason: str | None) -> str:
    """Why time is given back: required — the protocol logs the cause."""
    text = validate_reason(reason)
    if len(text) < CAUSE_MIN_CHARS:
        raise ClockError(
            "Say what happened — a sentence on the failure or interruption that cost the time."
        )
    return text


def validate_minutes(
    minutes, *, task_seconds: int, already_seconds: int, on_clock_seconds: int | None = None
) -> int:
    """Whole minutes to give back, and the protocol's limit: a session is
    extended only if less than half of it was lost. Time lost is part of
    the time that has passed, so it cannot be more than is on the clock
    (`on_clock_seconds`) — which is what catches a mistyped figure."""
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise ClockError("Give the time lost in whole minutes.")
    if minutes < 1:
        raise ClockError("Give the time lost in whole minutes — at least 1.")
    half = task_seconds / 2
    if already_seconds + minutes * 60 >= half:
        limit = max(0, int((half - already_seconds - 1) // 60))
        raise ClockError(
            "The protocol gives time back only when less than half the session was lost"
            + (
                f" — at most {limit} more minute{'' if limit == 1 else 's'} here."
                if limit >= 1
                else "."
            )
            + " For a longer loss, close the session as interrupted and tell the PI."
        )
    if on_clock_seconds is not None and minutes * 60 > on_clock_seconds:
        passed = on_clock_seconds // 60
        raise ClockError(
            f"Only {passed} minute{'' if passed == 1 else 's'} "
            f"{'has' if passed == 1 else 'have'} passed on this session's clock — the time "
            "lost can't be more than that."
        )
    return minutes


def _session_on_task(con, session_id: int) -> dict:
    """The study session, which must be on its main task: that is the
    only time there is a clock."""
    session = pdb.find_study_session(con, session_id)
    if session is None or not session.get("study_token"):
        raise LookupError("Study session not found")
    state = session["state"]
    if state in ("briefing", "tutorial"):
        raise ClockConflict(
            "not_on_task",
            "The clock runs only during the main task, and this session hasn't started it yet.",
        )
    if state != "active":
        raise ClockConflict(
            "not_on_task", "This session's main task is over, so there is no clock to change."
        )
    return session


def pause(con, *, session_id: int, actor_id: int, reason: str = "") -> dict:
    """Stop the clock. Refused if it is already stopped, or if the
    session is not on its main task."""
    note = validate_reason(reason)
    _session_on_task(con, session_id)
    if running_pause(con, session_id) is not None:
        raise ClockConflict("already_paused", "The clock is already paused.")
    at = now_utc()
    row = con.execute(
        "INSERT INTO session_clock_adjustments (session_id, kind, started_at_utc, reason, "
        "started_by) VALUES (?, ?, ?, ?, ?) RETURNING id",
        [session_id, KIND_PAUSE, at, note, actor_id],
    ).fetchone()
    logger.info(
        "Task clock paused: session=%d adjustment=%d by actor=%d note=%r",
        session_id,
        row[0],
        actor_id,
        note,
    )
    return running_pause(con, session_id)


def resume(con, *, session_id: int, actor_id: int | None) -> dict:
    """Start the clock again, and store how long it was stopped."""
    session = pdb.find_study_session(con, session_id)
    if session is None or not session.get("study_token"):
        raise LookupError("Study session not found")
    running = running_pause(con, session_id)
    if running is None:
        raise ClockConflict("not_paused", "The clock isn't paused.")
    return _end_pause(con, running, actor_id, why="resumed")


def close_running(con, *, session_id: int, actor_id: int | None) -> dict | None:
    """End a pause because its session has ended (closed as interrupted
    while the clock was stopped). None if no pause was in force."""
    running = running_pause(con, session_id)
    if running is None:
        return None
    return _end_pause(con, running, actor_id, why="session closed")


def _end_pause(con, running: dict, actor_id: int | None, *, why: str) -> dict:
    at = now_utc()
    seconds = _seconds_between(running["started_at_utc"], at)
    con.execute(
        "UPDATE session_clock_adjustments SET ended_at_utc = ?, seconds = ?, ended_by = ? "
        "WHERE id = ? AND ended_at_utc IS NULL",
        [at, seconds, actor_id, running["id"]],
    )
    logger.info(
        "Task clock pause ended (%s): session=%d adjustment=%d length_s=%d by actor=%s",
        why,
        running["session_id"],
        running["id"],
        seconds,
        actor_id,
    )
    return {**running, "ended_at_utc": at, "seconds": seconds, "ended_by": actor_id}


def give_back(
    con,
    *,
    session_id: int,
    actor_id: int,
    minutes: int,
    reason: str,
    kind: str = "technical_failure",
    task_seconds: int,
) -> dict:
    """Give back time a failure or interruption cost, and log the
    deviation with its length and cause — one act, one transaction."""
    if kind not in TIME_LOST_KINDS:
        raise ClockError(
            "Time is given back for a technical failure or an interruption — choose one."
        )
    cause = validate_cause(reason)
    _session_on_task(con, session_id)
    clock = totals(con, session_id)
    already = clock["time_given_back_seconds"]
    on_clock = effective_elapsed(pdb.session_state_elapsed_seconds(con, session_id), clock)
    minutes = validate_minutes(
        minutes, task_seconds=task_seconds, already_seconds=already, on_clock_seconds=on_clock
    )
    at = now_utc()
    con.execute("BEGIN")
    try:
        deviation = pdb.create_session_deviation(
            con,
            session_id=session_id,
            kind=kind,
            note=f"{cause} — {minutes} min given back on the clock",
            minutes=minutes,
            logged_by=actor_id,
        )
        row = con.execute(
            "INSERT INTO session_clock_adjustments (session_id, kind, started_at_utc, "
            "ended_at_utc, seconds, reason, started_by, ended_by, deviation_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            [
                session_id,
                KIND_TIME_LOST,
                at,
                at,
                minutes * 60,
                cause,
                actor_id,
                actor_id,
                deviation["id"],
            ],
        ).fetchone()
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    logger.info(
        "Time given back on the task clock: session=%d adjustment=%d minutes=%d kind=%s "
        "deviation=%d total_given_back_s=%d by actor=%d cause=%r",
        session_id,
        row[0],
        minutes,
        kind,
        deviation["id"],
        already + minutes * 60,
        actor_id,
        cause,
    )
    return {
        "id": row[0],
        "session_id": session_id,
        "kind": KIND_TIME_LOST,
        "seconds": minutes * 60,
        "reason": cause,
        "deviation_id": deviation["id"],
    }
