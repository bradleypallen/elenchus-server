"""
study_log.py — the study's protocol log.

The data management plan: "An append-only deviations log will record
protocol deviations, withdrawals and data requests from the first pilot
session."

Two parts of that log already have a home: a deviation in a session is
logged on the session (`session_deviations`), and a withdrawal in
`withdrawals` (withdrawal.py). This module holds what neither can:

- a **deviation not tied to one session** — an enrolment made in error,
  a link sent to the wrong person, a session held outside its window;
- a **data request** — a participant or a judge asks to see, or to have
  corrected, what the study holds about them. (A request to have it
  deleted is a withdrawal, and is recorded there.)

`combined` puts the three together, oldest first, as the one log the
plan describes — for the Study tab and for the export.

An entry is the staff's own sentence about what happened: the code of
the person concerned if there is one, **never a name and never the
content of anyone's material**. Entries are never updated or deleted (a
test greps the package). Timestamps are explicit naive UTC.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime

from . import withdrawal
from .db import platform as pdb

logger = logging.getLogger(__name__)

KINDS = {
    "deviation": "a deviation from the protocol, not tied to one session",
    "data_request": "a request to see or correct the data held about someone",
    "other": "something else the record of the study should show",
}
NOTE_MIN_CHARS = 10
NOTE_MAX_CHARS = 1000


class LogError(ValueError):
    """The entry cannot be recorded as given; the message says why."""


def now_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(ts: datetime | None) -> str | None:
    return ts.isoformat() + "Z" if ts is not None else None


def validate(con, study_id: str, *, kind, participant_code, happened_on, note):
    """An entry, checked: a known kind; a participant code of this study
    or none; a day not in the future; a sentence."""
    if kind not in KINDS:
        raise LogError("Choose what kind of entry this is: " + ", ".join(KINDS) + ".")
    code = (participant_code or "").strip()
    if code and code not in {
        p["participant_code"] for p in pdb.list_study_participants(con, study_id)
    }:
        raise LogError(
            f"{code!r} is not a participant code of this study. Leave it empty if none applies."
        )
    today = now_utc().date()
    if happened_on in (None, ""):
        day = today
    else:
        try:
            day = date.fromisoformat(str(happened_on))
        except ValueError:
            raise LogError("The day it happened is a date, as YYYY-MM-DD.") from None
    if day > today:
        raise LogError("The day it happened cannot be in the future.")
    text = " ".join(note.split()) if isinstance(note, str) else ""
    if not NOTE_MIN_CHARS <= len(text) <= NOTE_MAX_CHARS:
        raise LogError(
            f"Say what happened, in a sentence ({NOTE_MIN_CHARS} to {NOTE_MAX_CHARS} characters). "
            "Use the participant's code, never a name."
        )
    return kind, code, day, text


def record(con, *, study_id: str, actor: dict, kind, participant_code, happened_on, note) -> dict:
    """Add an entry to the study's log."""
    if pdb.find_study_config(con, study_id) is None:
        raise LookupError("Study not found")
    kind, code, day, text = validate(
        con,
        study_id,
        kind=kind,
        participant_code=participant_code,
        happened_on=happened_on,
        note=note,
    )
    entry_id = con.execute("SELECT nextval('study_log_entries_seq')").fetchone()[0]
    con.execute(
        "INSERT INTO study_log_entries (id, study_id, kind, participant_code, happened_on, note, "
        "logged_by, logged_by_name, logged_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [entry_id, study_id, kind, code, day, text, actor["id"], actor.get("display_name") or "",
         now_utc()],
    )  # fmt: skip
    logger.warning(
        "Protocol log entry: id=%d study=%s kind=%s participant=%s happened_on=%s chars=%d "
        "by actor=%d",
        entry_id,
        study_id,
        kind,
        code or "-",
        day,
        len(text),
        actor["id"],
    )
    return next(e for e in entries(con, study_id) if e["id"] == entry_id)


def entries(con, study_id: str) -> list[dict]:
    """The study's own log entries, oldest first."""
    rows = con.execute(
        "SELECT id, kind, participant_code, happened_on, note, logged_by, logged_by_name, "
        "logged_at_utc FROM study_log_entries WHERE study_id = ? ORDER BY id",
        [study_id],
    ).fetchall()
    return [
        {
            "id": r[0],
            "kind": r[1],
            "participant_code": r[2] or None,
            "happened_on": r[3].isoformat(),
            "note": r[4],
            "logged_by": r[5],
            "logged_by_name": r[6],
            "logged_at_utc": _iso(r[7]),
        }
        for r in rows
    ]


def _code_of_session(con, session_id: int) -> tuple[str | None, int | None]:
    session = pdb.find_study_session(con, session_id) or {}
    token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
    participant = (
        pdb.find_study_participant(con, token["participant_id"])
        if token.get("participant_id") is not None
        else None
    )
    return (participant["participant_code"] if participant else None), token.get("period")


def combined(con, study_id: str) -> list[dict]:
    """The one log the plan describes: every session's deviations, every
    withdrawal and every entry made here, oldest first. Each line says
    where it comes from; none carries a name."""
    names = {
        r[0]: r[1] or "" for r in con.execute("SELECT id, display_name FROM actors").fetchall()
    }
    lines = []
    for d in pdb.list_session_deviations(con, study_id=study_id):
        code, period = _code_of_session(con, d["session_id"])
        lines.append(
            {
                "source": "session",
                "kind": d["kind"],
                "participant_code": code,
                "period": period,
                "at": str(d["logged_at"]),
                "note": d["note"],
                "by": names.get(d["logged_by"], "") if d["logged_by"] else "the platform",
            }
        )
    for w in withdrawal.log_view(con, study_id):
        lines.append(
            {
                "source": "withdrawal",
                "kind": f"withdrawal, data {w['data']}",
                "participant_code": w["participant_code"],
                "period": None,
                "at": w["recorded_at_utc"],
                "note": (
                    ("a judge. " if w["subject"] == withdrawal.SUBJECT_JUDGE else "")
                    + f"Asked on {w['asked_on']}."
                    + (f" {w['note']}" if w["note"] else "")
                ),
                "by": w["recorded_by_name"],
            }
        )
    for e in entries(con, study_id):
        lines.append(
            {
                "source": "study",
                "kind": e["kind"],
                "participant_code": e["participant_code"],
                "period": None,
                "at": e["logged_at_utc"],
                "note": f"On {e['happened_on']}: {e['note']}",
                "by": e["logged_by_name"],
            }
        )
    return sorted(lines, key=lambda line: str(line["at"]).replace("T", " "))
