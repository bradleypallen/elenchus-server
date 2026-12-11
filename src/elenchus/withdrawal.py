"""
withdrawal.py — a participant or a judge withdraws; their data is kept or erased.

The approved procedure, in the study's own words:

- "A participant may stop at any time, without giving a reason … If
  someone stops during a session, the administrator asks whether the data
  collected so far may be kept; if not, it is deleted."
- "A participant may ask for their data to be deleted at any time before
  it is published openly … Their sessions, texts and records are then
  removed from the study server within 30 days … and they drop out of
  backups as those rotate. Each withdrawal is logged."
- "Judges may likewise withdraw and have their ratings deleted at any
  time before publication."

So a withdrawal is one of two things, and `withdrawals` (platform
migration `0035`) logs both:

**Data kept** (`stop_participant`, `DATA_KEPT`) — the person is leaving
and agrees that what has been collected stays. A session under way is
closed as interrupted, session links not yet opened are voided, and from
then on nothing of theirs can be scheduled or started. For a judge: their
queue in the study closes; what they rated stays.

**Data erased** (`DATA_ERASED`) — **the one place a study's records are
deleted through the application.** For a participant: everything their
sessions produced — the dialogues, drafts and capture logs (the
per-session databases, removed by the caller), the content of the
submitted texts, the questionnaire answers, the session log, deviations
and clock records, and the interview transcript's text — and what
identifies them on the roster: the name they were enrolled under and
their screening answers. For a judge: their ratings, justifications,
rankings and guesses in the study, and their assignments.

What an erasure deliberately leaves:

- **the panel's ratings of the participant's texts** — ratings,
  justifications, rankings and guesses — which are the judges' work and
  are reported under the participant's code (the PI's decision,
  2026-12-11). For them to mean anything, each submitted text keeps its
  row (which text, condition, topic, length) with its content gone. A
  pair no judge had begun is taken out of the queues; no judge is shown
  an erased participant's pair again;

- **the participant row itself — the code and the allocated cell** — so
  the randomization sequence the study registered can still be checked
  against what was allocated;
- **the consent record**, marked by the withdrawal's own row: it is the
  evidence that what was collected, was collected with consent;
- **session and link rows as tombstones** (that a session was opened and
  when it was closed, no content) and **the cost rows** (tokens and
  money, no content), so the session count and the accounts still add up;
- **this log** — the code, the day they asked, who recorded it, and how
  many records of each kind were removed. Never any content.

An erasure is recorded **before** it begins (`erased_at_utc` NULL) and
completed when everything is gone, so one that was interrupted shows as
unfinished and can be run again: every step tolerates rows that are
already gone.

Backups are outside the application's reach here: the data leaves them
as they rotate (`ELENCHUS_BACKUP_RETENTION_DAYS`), and copies already
downloaded are the people's who downloaded them — `export_downloads`
lists them from the audit log so they can be told.

The module reads and writes the platform database only; the caller holds
the platform lock, removes the per-session databases and the stored
export archives, and calls `finish`. Timestamps are explicit naive UTC.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime

from . import audit_log, interview_transcripts, session_clock
from .db import platform as pdb

logger = logging.getLogger(__name__)

SUBJECT_PARTICIPANT = "participant"
SUBJECT_JUDGE = "judge"
DATA_KEPT = "kept"
DATA_ERASED = "erased"
NOTE_MAX_CHARS = 500
# What the study promised: removed from the server within this many days
# of the person asking.
PROMISED_DAYS = 30
LIVE_STATES = ("briefing", "tutorial", "active", "post_session", "surveyed")
_TRANSCRIPT_REASON = "The participant withdrew and asked for their data to be deleted."


class WithdrawalError(ValueError):
    """What was submitted cannot be recorded; the message says why."""


class WithdrawalConflict(Exception):
    """The act does not fit the state of things (already withdrawn, …)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def now_utc() -> datetime:
    """Naive UTC, as the table's timestamps are."""
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(ts: datetime | None) -> str | None:
    return ts.isoformat() + "Z" if ts is not None else None


def validate(data, asked_on, note) -> tuple[str, date, str]:
    """`data` is kept or erased; `asked_on` is the day the person asked
    (today if not said, never in the future); the note is optional and
    short — the staff's own words, never the person's."""
    if data not in (DATA_KEPT, DATA_ERASED):
        raise WithdrawalError("Say whether their data is kept or erased.")
    today = now_utc().date()
    if asked_on in (None, ""):
        day = today
    else:
        try:
            day = date.fromisoformat(str(asked_on))
        except ValueError:
            raise WithdrawalError("The day they asked is a date, as YYYY-MM-DD.") from None
    if day > today:
        raise WithdrawalError("The day they asked cannot be in the future.")
    text = " ".join((note or "").split()) if isinstance(note, str) else ""
    if len(text) > NOTE_MAX_CHARS:
        raise WithdrawalError(f"The note is at most {NOTE_MAX_CHARS} characters.")
    return data, day, text


# ─── The log ─────────────────────────────────────────────────────────

_COLUMNS = (
    "id, study_id, subject, participant_id, participant_code, judge_actor_id, data, asked_on, "
    "note, recorded_by, recorded_by_name, recorded_at_utc, erased, erased_at_utc"
)
_KEYS = [c.strip() for c in _COLUMNS.split(",")]


def _row(row) -> dict:
    out = dict(zip(_KEYS, row, strict=True))
    out["erased"] = json.loads(out["erased"]) if out["erased"] else None
    return out


def list_for_study(con, study_id: str) -> list[dict]:
    rows = con.execute(
        f"SELECT {_COLUMNS} FROM withdrawals WHERE study_id = ? ORDER BY id", [study_id]
    ).fetchall()
    return [_row(r) for r in rows]


def _rows_for(con, *, participant_id=None, study_id=None, judge_actor_id=None) -> list[dict]:
    if participant_id is not None:
        rows = con.execute(
            f"SELECT {_COLUMNS} FROM withdrawals WHERE subject = ? AND participant_id = ? "
            "ORDER BY id",
            [SUBJECT_PARTICIPANT, participant_id],
        ).fetchall()
    else:
        rows = con.execute(
            f"SELECT {_COLUMNS} FROM withdrawals WHERE subject = ? AND study_id = ? "
            "AND judge_actor_id = ? ORDER BY id",
            [SUBJECT_JUDGE, study_id, judge_actor_id],
        ).fetchall()
    return [_row(r) for r in rows]


def _state(rows: list[dict]) -> dict | None:
    """Where someone stands, from their withdrawal rows: None if they
    have not withdrawn; otherwise whether their data was kept or erased
    (an erasure outranks an earlier 'kept'), and whether an erasure that
    was begun has finished."""
    if not rows:
        return None
    erasures = [r for r in rows if r["data"] == DATA_ERASED]
    row = erasures[-1] if erasures else rows[-1]
    return {
        "id": row["id"],
        "data": row["data"],
        "asked_on": row["asked_on"].isoformat(),
        "recorded_at_utc": _iso(row["recorded_at_utc"]),
        "recorded_by_name": row["recorded_by_name"],
        "note": row["note"],
        "complete": row["data"] == DATA_KEPT or row["erased_at_utc"] is not None,
        "erased": row["erased"],
        "erased_at_utc": _iso(row["erased_at_utc"]),
    }


def participant_state(con, participant_id: int | None) -> dict | None:
    if participant_id is None:
        return None
    return _state(_rows_for(con, participant_id=participant_id))


def judge_state(con, study_id: str, judge_actor_id: int) -> dict | None:
    return _state(_rows_for(con, study_id=study_id, judge_actor_id=judge_actor_id))


def is_withdrawn(con, participant_id: int | None) -> bool:
    return participant_state(con, participant_id) is not None


def is_erased(con, participant_id: int | None) -> bool:
    state = participant_state(con, participant_id)
    return state is not None and state["data"] == DATA_ERASED


def judge_withdrawn(con, study_id: str | None, judge_actor_id: int) -> bool:
    return bool(study_id) and judge_state(con, study_id, judge_actor_id) is not None


def open_record(
    con,
    *,
    study_id: str,
    subject: str,
    data: str,
    asked_on: date,
    note: str,
    actor: dict,
    participant: dict | None = None,
    judge_actor_id: int | None = None,
) -> int:
    """Write the withdrawal's row. A 'kept' row is complete as written;
    an 'erased' row is completed by `finish`."""
    withdrawal_id = con.execute("SELECT nextval('withdrawals_seq')").fetchone()[0]
    con.execute(
        "INSERT INTO withdrawals (id, study_id, subject, participant_id, participant_code, "
        "judge_actor_id, data, asked_on, note, recorded_by, recorded_by_name, recorded_at_utc) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            withdrawal_id,
            study_id,
            subject,
            participant["id"] if participant else None,
            participant["participant_code"] if participant else None,
            judge_actor_id,
            data,
            asked_on,
            note,
            actor["id"],
            actor.get("display_name") or "",
            now_utc(),
        ],
    )
    logger.warning(
        "Withdrawal recorded: id=%d study=%s %s=%s data=%s asked_on=%s by actor=%d",
        withdrawal_id,
        study_id,
        subject,
        participant["participant_code"] if participant else judge_actor_id,
        data,
        asked_on,
        actor["id"],
    )
    return withdrawal_id


def finish(con, withdrawal_id: int, erased: dict) -> None:
    """An erasure has run to its end: record what was removed (counts
    only). The row's one update."""
    con.execute(
        "UPDATE withdrawals SET erased = ?, erased_at_utc = ? "
        "WHERE id = ? AND erased_at_utc IS NULL",
        [json.dumps(erased, sort_keys=True), now_utc(), withdrawal_id],
    )
    logger.warning("Erasure finished: withdrawal=%d removed=%s", withdrawal_id, erased)


def unfinished(con, study_id: str) -> list[dict]:
    """Erasures that were begun and did not finish."""
    return [
        r
        for r in list_for_study(con, study_id)
        if r["data"] == DATA_ERASED and r["erased_at_utc"] is None
    ]


# ─── A participant ───────────────────────────────────────────────────


def _tokens(con, participant: dict) -> list[dict]:
    return [
        t
        for t in pdb.list_participant_tokens(con, study_id=participant["study_id"])
        if t.get("participant_id") == participant["id"]
    ]


def _session_ids(con, participant: dict) -> list[int]:
    return sorted({t["session_id"] for t in _tokens(con, participant) if t.get("session_id")})


def session_actor_ids(con, participant: dict) -> list[int]:
    """The passwordless actors behind a participant's session links —
    the owners of that participant's per-session databases."""
    return sorted({t["actor_id"] for t in _tokens(con, participant)})


def stop_participant(con, participant: dict, *, actor_id: int) -> dict:
    """End a participant's part in the study: close a session under way
    as interrupted (with its deviation, and its pause if one is running)
    and void the session links not yet opened. Idempotent."""
    closed = voided = 0
    for token in _tokens(con, participant):
        if token["status"] == "scheduled":
            voided += bool(pdb.void_participant_token(con, token["token"]))
        session = pdb.find_study_session(con, token["session_id"]) if token["session_id"] else None
        if session is not None and session["state"] in LIVE_STATES:
            was = session["state"]
            if pdb.advance_session_state(con, session["id"], "interrupted") is not None:
                session_clock.close_running(con, session_id=session["id"], actor_id=actor_id)
                pdb.create_session_deviation(
                    con,
                    session_id=session["id"],
                    kind="interruption",
                    note=f"closed because the participant withdrew, while {was}",
                    logged_by=actor_id,
                )
                closed += 1
    return {"sessions_closed": closed, "links_voided": voided}


def _in(ids: list[int]) -> str:
    """A literal list for an IN clause — of integers this module read
    from the database itself."""
    return "(" + ", ".join(str(int(i)) for i in ids) + ")" if ids else "(NULL)"


def _delete(con, sql: str) -> int:
    return len(con.execute(sql + " RETURNING 1").fetchall())


def erase_participant_rows(con, participant: dict, *, actor_id: int) -> dict:
    """Remove a participant's study records from the platform database —
    one transaction — and return how many of each kind went. The
    per-session databases are the caller's to remove, before this.

    **The panel's ratings of their texts stay** (the PI's decision,
    2026-12-11): ratings, justifications, rankings and guesses are the
    judges' work and are reported under the participant's code. So a
    submitted text keeps its row — which text it was, its condition and
    topic, its length — and loses its content; and a pair that no judge
    had begun is taken out of the queues, since there is nothing left to
    read."""
    sessions = _in(_session_ids(con, participant))
    actors = _in(session_actor_ids(con, participant))
    texts = _in(
        [
            r[0]
            for r in con.execute(
                f"SELECT id FROM study_texts WHERE session_id IN {sessions}"
            ).fetchall()
        ]
    )
    # Pairs nobody has started: no rating of either text, no ranking.
    untouched = _in(
        [
            r[0]
            for r in con.execute(
                "SELECT p.id FROM text_pair_assignments p WHERE p.participant_id = ? "
                "AND p.status = 'pending' "
                "AND NOT EXISTS (SELECT 1 FROM text_pair_rankings k WHERE k.pair_id = p.id) "
                "AND NOT EXISTS (SELECT 1 FROM text_assignments a JOIN text_ratings r "
                "ON r.assignment_id = a.id WHERE a.pair_id = p.id)",
                [participant["id"]],
            ).fetchall()
        ]
    )
    transcript = next(
        (
            t
            for t in interview_transcripts.list_for_study(con, participant["study_id"])
            if t["participant_id"] == participant["id"] and not t.get("removed")
        ),
        None,
    )
    removed: dict[str, int] = {}
    con.execute("BEGIN")
    try:
        _delete(con, f"DELETE FROM text_assignments WHERE pair_id IN {untouched}")
        removed["pairs_unassigned"] = _delete(
            con, f"DELETE FROM text_pair_assignments WHERE id IN {untouched}"
        )
        removed["texts"] = len(
            con.execute(
                f"UPDATE study_texts SET content = '' WHERE id IN {texts} AND content <> '' "
                "RETURNING 1"
            ).fetchall()
        )
        removed["questionnaires"] = _delete(
            con, f"DELETE FROM survey_responses WHERE session_id IN {sessions}"
        )
        removed["session_log_entries"] = _delete(
            con, f"DELETE FROM session_log_entries WHERE session_id IN {sessions}"
        )
        removed["deviations"] = _delete(
            con, f"DELETE FROM session_deviations WHERE session_id IN {sessions}"
        )
        removed["clock_records"] = _delete(
            con, f"DELETE FROM session_clock_adjustments WHERE session_id IN {sessions}"
        )
        _delete(con, f"DELETE FROM study_reports WHERE session_id IN {sessions}")
        _delete(con, f"DELETE FROM auth_sessions WHERE actor_id IN {actors}")
        # What identifies them on the roster. The code and the allocated
        # cell stay: they are the randomization record.
        con.execute(
            "UPDATE study_participants SET display_name = '', notes = '', "
            "ontology_experience = '', prior_llm_use = '', nominated_topic = FALSE "
            "WHERE id = ?",
            [participant["id"]],
        )
        con.execute(f"UPDATE sessions SET base_id = NULL WHERE id IN {sessions}")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    removed["interview_transcript"] = 0
    if transcript is not None:
        # Its own act, with its own audit-log row: the text is wiped and
        # the row kept, as for any removed transcript.
        interview_transcripts.remove(
            con,
            transcript_id=transcript["id"],
            study_id=participant["study_id"],
            actor_id=actor_id,
            reason=_TRANSCRIPT_REASON,
        )
        removed["interview_transcript"] = 1
    return removed


# ─── A judge ─────────────────────────────────────────────────────────


def erase_judge_rows(con, study_id: str, judge_actor_id: int) -> dict:
    """Remove a judge's ratings, justifications, rankings and guesses in
    a study, and their assignments — one transaction."""
    pair_rows = con.execute(
        "SELECT id, label_a_text_id, label_b_text_id FROM text_pair_assignments "
        "WHERE study_id = ? AND judge_actor_id = ?",
        [study_id, judge_actor_id],
    ).fetchall()
    pairs = _in([r[0] for r in pair_rows])
    texts = _in([t for r in pair_rows for t in (r[1], r[2])])
    assignments = _in(
        [
            r[0]
            for r in con.execute(
                f"SELECT id FROM text_assignments WHERE judge_actor_id = ? AND pair_id IN {pairs}",
                [judge_actor_id],
            ).fetchall()
        ]
    )
    removed: dict[str, int] = {}
    con.execute("BEGIN")
    try:
        removed["ratings"] = _delete(
            con, f"DELETE FROM text_ratings WHERE assignment_id IN {assignments}"
        )
        removed["checklists"] = _delete(
            con, f"DELETE FROM text_checklist_responses WHERE assignment_id IN {assignments}"
        )
        removed["condition_guesses"] = _delete(
            con,
            "DELETE FROM text_condition_guesses "
            f"WHERE judge_actor_id = {int(judge_actor_id)} AND text_id IN {texts}",
        )
        removed["rankings"] = _delete(
            con, f"DELETE FROM text_pair_rankings WHERE pair_id IN {pairs}"
        )
        _delete(con, f"DELETE FROM text_assignments WHERE id IN {assignments}")
        removed["pairs_assigned"] = _delete(
            con, f"DELETE FROM text_pair_assignments WHERE id IN {pairs}"
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return removed


# ─── What the application cannot reach ───────────────────────────────


def export_downloads(con, study_id: str, *, before: datetime | None = None) -> list[dict]:
    """Who downloaded an export of this study, and when — the copies
    outside the server that an erasure cannot reach, so their holders can
    be told. From the audit log."""
    rows = con.execute(
        "SELECT actor_name, subject, at_utc FROM audit_log "
        "WHERE action = ? AND study_id = ? ORDER BY id",
        [audit_log.EXPORT_DOWNLOADED, study_id],
    ).fetchall()
    return [
        {"by": r[0] or "", "file": r[1] or "", "at_utc": _iso(r[2])}
        for r in rows
        if before is None or r[2] <= before
    ]


# ─── Views ───────────────────────────────────────────────────────────


def log_view(con, study_id: str) -> list[dict]:
    """The study's withdrawals, for its staff: who by code (a judge by
    name — the staff know them by it), kept or erased, when."""
    names = {
        r[0]: r[1] or "" for r in con.execute("SELECT id, display_name FROM actors").fetchall()
    }
    return [
        {
            "id": r["id"],
            "subject": r["subject"],
            "participant_code": r["participant_code"],
            "judge_name": names.get(r["judge_actor_id"], "") if r["judge_actor_id"] else None,
            "data": r["data"],
            "asked_on": r["asked_on"].isoformat(),
            "note": r["note"],
            "recorded_by_name": r["recorded_by_name"],
            "recorded_at_utc": _iso(r["recorded_at_utc"]),
            "complete": r["data"] == DATA_KEPT or r["erased_at_utc"] is not None,
            "erased": r["erased"],
            "erased_at_utc": _iso(r["erased_at_utc"]),
            "days_to_erase": (
                (r["erased_at_utc"].date() - r["asked_on"]).days
                if r["erased_at_utc"] is not None
                else None
            ),
        }
        for r in list_for_study(con, study_id)
    ]


def export_view(con, study_id: str) -> list[dict]:
    """The study export's `withdrawals.json`: the flow of people through
    the study. Under the code or the judge's actor id (the export
    pseudonymizes it); the note stays on the server."""
    return [
        {
            "subject": r["subject"],
            "participant_code": r["participant_code"],
            "judge_actor_id": r["judge_actor_id"],
            "data": r["data"],
            "asked_on": r["asked_on"].isoformat(),
            "recorded_at_utc": _iso(r["recorded_at_utc"]),
            "recorded_by": r["recorded_by"],
            "erased": r["erased"],
            "erased_at_utc": _iso(r["erased_at_utc"]),
        }
        for r in list_for_study(con, study_id)
    ]
