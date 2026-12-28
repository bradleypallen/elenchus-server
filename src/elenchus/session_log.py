"""
session_log.py — the administrator's log of a study session.

The session protocol ends with a log sheet, "completed by the
administrator at the end of every session, before leaving the call".
Most of its fields the application already records, so the sheet here
(`sheet`) is read from the record and only two things are asked of the
person:

    field on the protocol's sheet            where it comes from
    ---------------------------------------  ---------------------------------
    participant code, session number,        the participant row, the link,
      date, start and end time                 the session
    sequence and condition; topic            the allocation, the link
    consent confirmed aloud (yes / no)       ** the administrator **
    model identifier shown by the            the study's designated model, the
      application                              configured model, and what the
                                               provider reported for this
                                               session's calls (`usage`)
    pauses, with lengths                     session_clock.py
    deviations, with length and cause        the deviations log
    text submitted at (minute)               the submitted text
    questionnaires completed (yes / no)      the survey responses
    anything the participant said about      ** the administrator **
      foreknowledge, distress, or the
      procedure
    administrator's name                     whoever saves the log

An entry (`record`) stores the two answers, the model identifiers as they
stood when it was saved — that is what "shown by the application" means
on the day — and who saved it, by id and by name as it was then. **Every
submission is kept; the newest is the session's log** (`latest`), so a
slip is corrected by saving again and the history shows it. Nothing is
updated or deleted.

The remarks are the administrator's words about a participant: the form
asks for them under the participant's code, and they go into the study
export with the rest of the session, where the code is all there is.

Platform migration `0030`, table `session_log_entries`. The module reads
and writes the platform database only; callers hold the platform lock.
Timestamps are explicit naive UTC. Bump `FORM_VERSION` when the wording
of either question changes — it is stamped on every entry.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from . import consent, designated_model, questionnaires, session_clock, study_enrolment
from .db import platform as pdb

logger = logging.getLogger(__name__)

FORM_VERSION = "1"
# The two things the administrator answers, in the protocol's words.
QUESTIONS = {
    "consent_confirmed": "Consent confirmed aloud at the start of this session",
    "remarks": "Anything the participant said about foreknowledge, distress, or the procedure",
}
REMARKS_MAX_CHARS = 4000


class LogError(ValueError):
    """A log the form refuses, with a sentence for the person at the
    screen (the route answers 422)."""


def now_utc() -> datetime:
    """Naive UTC, as every `logged_at_utc` is."""
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(ts: datetime | None) -> str | None:
    return ts.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z") if ts else None


def validate(consent_confirmed, remarks) -> tuple[bool, str]:
    if not isinstance(consent_confirmed, bool):
        raise LogError("Say whether consent was confirmed aloud at the start: yes or no.")
    text = (remarks or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > REMARKS_MAX_CHARS:
        raise LogError(f"Keep the remarks under {REMARKS_MAX_CHARS} characters.")
    return consent_confirmed, text


_COLUMNS = (
    "id, session_id, consent_confirmed, remarks, model_configured, models_reported, "
    "form_version, logged_by, logged_by_name, logged_at_utc"
)


def _row(row) -> dict:
    try:
        reported = json.loads(row[5]) if row[5] else []
    except ValueError:
        reported = []
    return {
        "id": row[0],
        "session_id": row[1],
        "consent_confirmed": bool(row[2]),
        "remarks": row[3],
        "model_configured": row[4],
        "models_reported": reported,
        "form_version": row[6],
        "logged_by": row[7],
        "logged_by_name": row[8],
        "logged_at_utc": row[9],
    }


def entries(con, session_id: int) -> list[dict]:
    """Every submission for a session, oldest first — the record as
    stored (what the export takes, less the name)."""
    rows = con.execute(
        f"SELECT {_COLUMNS} FROM session_log_entries WHERE session_id = ? ORDER BY id",
        [session_id],
    ).fetchall()
    return [_row(r) for r in rows]


def latest(con, session_id: int) -> dict | None:
    """The session's log: its newest entry."""
    row = con.execute(
        f"SELECT {_COLUMNS} FROM session_log_entries WHERE session_id = ? ORDER BY id DESC LIMIT 1",
        [session_id],
    ).fetchone()
    return _row(row) if row else None


def describe(entry: dict | None) -> dict | None:
    """An entry for the administrator's screen (the time as a UTC string)."""
    if entry is None:
        return None
    return {**entry, "logged_at_utc": _iso(entry["logged_at_utc"])}


def models_reported(con, actor_id: int) -> list[str]:
    """The model identifiers the provider reported for a session's calls
    (falling back to the name requested where a provider reports none),
    in order of first use. A study link has its own actor, so its calls
    are that session's — the tutorial's included."""
    rows = con.execute(
        "SELECT COALESCE(NULLIF(response_model, ''), model) AS m, MIN(id) FROM usage "
        "WHERE actor_id = ? GROUP BY m ORDER BY MIN(id)",
        [actor_id],
    ).fetchall()
    return [r[0] for r in rows if r[0]]


def _study_session(con, session_id: int) -> dict:
    session = pdb.find_study_session(con, session_id)
    if session is None or not session.get("study_token"):
        raise LookupError("Study session not found")
    return session


def record(
    con,
    *,
    session_id: int,
    actor: dict,
    consent_confirmed,
    remarks: str = "",
    model_configured: str = "",
) -> dict:
    """Save the administrator's log for a session. Every submission is a
    new row; the newest counts."""
    consent, text = validate(consent_confirmed, remarks)
    session = _study_session(con, session_id)
    reported = models_reported(con, session["actor_id"])
    at = now_utc()
    name = (actor.get("display_name") or actor.get("email") or "").strip()
    row = con.execute(
        "INSERT INTO session_log_entries (session_id, consent_confirmed, remarks, "
        "model_configured, models_reported, form_version, logged_by, logged_by_name, "
        "logged_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        [
            session_id,
            consent,
            text,
            model_configured or "",
            json.dumps(reported),
            FORM_VERSION,
            actor["id"],
            name,
            at,
        ],
    ).fetchone()
    previous = con.execute(
        "SELECT COUNT(*) FROM session_log_entries WHERE session_id = ? AND id < ?",
        [session_id, row[0]],
    ).fetchone()[0]
    # A "no" is a session that ran without the spoken confirmation the
    # protocol requires before it starts: say so where it will be seen.
    log = logger.info if consent else logger.warning
    log(
        "Session log saved: session=%d entry=%d consent_confirmed=%s remarks_chars=%d "
        "model_configured=%s models_reported=%s earlier_entries=%d by actor=%d%s",
        session_id,
        row[0],
        consent,
        len(text),
        model_configured or "-",
        reported,
        previous,
        actor["id"],
        "" if consent else " — CONSENT NOT CONFIRMED ALOUD",
    )
    return latest(con, session_id)


def sheet(con, session_id: int, *, model_configured: str, task_minutes: int) -> dict:
    """The protocol's log sheet for a session: what the application
    recorded, and the administrator's entry if there is one. Under the
    participant's code — never the name."""
    session = _study_session(con, session_id)
    token = pdb.find_participant_token(con, session["study_token"]) or {}
    participant = (
        pdb.find_study_participant(con, token["participant_id"])
        if token.get("participant_id") is not None
        else None
    )
    sequence = None
    if participant and participant.get("revealed_at") is not None:
        cell = study_enrolment.Cell(participant["first_condition"], participant["first_topic"])
        sequence = study_enrolment.sequence_letter(cell)
    text = pdb.find_study_text_for_session(con, session_id)
    answered = {r["instrument"] for r in pdb.list_survey_responses_for_session(con, session_id)}
    battery = questionnaires.battery(comparative=pdb.compares_two_sessions(con, session))
    done = [name for name in battery if name in answered]
    clock = session_clock.totals(con, session_id)
    all_entries = entries(con, session_id)
    return {
        "session_id": session_id,
        "study_id": token.get("study_id"),
        "participant_code": participant["participant_code"] if participant else None,
        "period": token.get("period"),
        "sequence": sequence,
        "condition": session.get("condition"),
        "topic_title": token.get("topic_title", ""),
        "state": session["state"],
        "opened_at": session.get("opened_at"),
        "closed_at": session.get("closed_at"),
        "task_minutes": task_minutes,
        # The written consent (consent.py), beside the spoken confirmation
        # the administrator answers for below: whether the study asks for
        # a form, and whether this participant's is in.
        "consent_form": (
            {k: v for k, v in consent.roster_view(con, participant).items() if k != "token"}
            if participant
            else None
        ),
        "models": {
            # The study's designated model, if it has one (designated_model.py):
            # what the two identifiers below are to be read against.
            "designated": (designated_model.current(con, token.get("study_id")) or {}).get(
                "model"
            ),
            "configured": model_configured or "",
            "reported": models_reported(con, session["actor_id"]),
        },
        "clock": clock,
        "adjustments": session_clock.describe(con, session_id),
        "deviations": pdb.list_session_deviations(con, session_id=session_id),
        "text": {
            "submitted": text is not None,
            "submitted_by": text["submitted_by"] if text else None,
            "submitted_at": text["submitted_at"] if text else None,
            "on_the_clock_seconds": text["active_elapsed_seconds"] if text else None,
            "word_count": text["word_count"] if text else None,
        },
        "questionnaires": {
            "order": list(battery),
            "completed": done,
            "complete": len(done) == len(battery),
        },
        "form": {
            "version": FORM_VERSION,
            "questions": QUESTIONS,
            "remarks_max": REMARKS_MAX_CHARS,
        },
        "entry": describe(all_entries[-1]) if all_entries else None,
        "earlier_entries": [describe(e) for e in all_entries[:-1]],
    }
