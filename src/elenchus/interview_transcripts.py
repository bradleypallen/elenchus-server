"""
interview_transcripts.py — the transcript of a participant's interview.

Each participant is interviewed once, straight after the second session
(about twenty minutes, by the session administrator). The study's data
management plan says how the recording is handled: it is made on the
interviewer's own device, transcribed there, the transcript is uploaded
to the server through the application, and the audio — with every local
copy — is deleted within 72 hours. **Audio never reaches the server.**
This module is the upload and what goes with it (platform migration
`0029`, table `interview_transcripts`; the Study tab, administrators
only).

- **Text only.** The upload is the transcript's text; a file that is not
  plain text is refused with a sentence saying what to do.
- **The deletion is confirmed, by a person, on the record.** Ticking the
  statement at upload, or pressing *Confirm* later, stores who confirmed
  it, when, and which wording (`STATEMENT_VERSION` — bump it on any
  change to `STATEMENT`). A transcript whose audio has not been confirmed
  deleted 72 hours after the interview shows as overdue.
- **One per participant.** A second upload is refused while the first
  stands; to replace a transcript, remove it and upload again.
- **Removing** takes the text out (`content` becomes empty) and leaves
  the row: what was held, who removed it, when and why. It is how a
  wrong file is corrected, and how a passage a participant asks to have
  taken out is honoured (remove, then upload the edited text).
- **Every act is in the audit log** (`audit_log.py`), written here and in
  the same transaction, so no route can upload, hand out or remove a
  transcript without its row: `upload`, `transcript_downloaded`,
  `upload_removed`. The log holds the participant's code, never the name
  and never any of the text.

The text is identifying. It is in no export; an administrator downloads
one transcript at a time. The callers hold the platform lock.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import UTC, date, datetime, timedelta

from . import audit_log

logger = logging.getLogger(__name__)

# What the interviewer confirms. Stored by version with each confirmation:
# bump STATEMENT_VERSION whenever a word of STATEMENT changes.
STATEMENT_VERSION = "1"
STATEMENT = (
    "I have deleted the audio recording of this interview from my device, together "
    "with every local copy of the recording and of this transcript, including the "
    "trash and any synced or backed-up folder."
)

AUDIO_DELETION_HOURS = 72
MAX_CHARS = 1_000_000
MIN_WORDS = 50
REASON_MIN_CHARS = 10
REASON_MAX_CHARS = 500

_COLUMNS = (
    "t.id, t.study_id, t.participant_id, t.interview_date, t.size_bytes, t.word_count, "
    "t.sha256, t.uploaded_by, t.uploaded_at_utc, t.audio_deleted_by, t.audio_deleted_at_utc, "
    "t.statement_version, t.removed_by, t.removed_at_utc, t.removed_reason"
)


class TranscriptError(ValueError):
    """Something about the upload is not acceptable; the message is for
    the person at the screen."""


class TranscriptConflict(Exception):
    """The act does not fit the state the transcript is in."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def now_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(ts: datetime | None) -> str | None:
    return ts.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z") if ts else None


def audio_due(interview_date: date) -> date:
    """The last day on which the audio may still exist: 72 hours on, in
    whole days, because the interview's date is what the interviewer
    knows."""
    return interview_date + timedelta(hours=AUDIO_DELETION_HOURS)


def validate_content(content) -> str:
    """The transcript as it will be stored: line endings made uniform,
    nothing else touched."""
    if not isinstance(content, str) or not content.strip():
        raise TranscriptError("The file is empty. Choose the transcript's text file.")
    if len(content) > MAX_CHARS:
        raise TranscriptError(
            f"The file is too large for a transcript ({len(content):,} characters; the "
            f"limit is {MAX_CHARS:,}). Check that it is the transcript and not something else."
        )
    if "\x00" in content or content.count("�") > max(5, len(content) // 100):
        raise TranscriptError(
            "This is not a plain-text file. Save the transcript as plain text (.txt) "
            "and choose that file. Audio is never uploaded."
        )
    text = content.replace("\r\n", "\n").replace("\r", "\n")
    words = len(text.split())
    if words < MIN_WORDS:
        raise TranscriptError(
            f"The file has only {words} words, which is too short to be an interview "
            f"transcript (at least {MIN_WORDS}). Check that it is the right file."
        )
    return text


def validate_date(value, *, today: date | None = None) -> date:
    today = today or now_utc().date()
    try:
        day = value if isinstance(value, date) else date.fromisoformat(str(value).strip())
    except ValueError:
        raise TranscriptError("Give the date of the interview as YYYY-MM-DD.") from None
    # A day's grace: the interviewer's evening can be tomorrow in UTC.
    if day > today + timedelta(days=1):
        raise TranscriptError("The interview date is in the future.")
    if day < today - timedelta(days=366):
        raise TranscriptError("The interview date is more than a year ago. Check the year.")
    return day


def validate_reason(reason) -> str:
    text = " ".join(str(reason or "").split())
    if len(text) < REASON_MIN_CHARS:
        raise TranscriptError(
            f"Say why in a sentence — at least {REASON_MIN_CHARS} characters. It is recorded."
        )
    if len(text) > REASON_MAX_CHARS:
        raise TranscriptError(f"Keep the reason under {REASON_MAX_CHARS} characters.")
    return text


def _name(con, actor_id: int | None) -> str | None:
    if actor_id is None:
        return None
    row = con.execute("SELECT display_name FROM actors WHERE id = ?", [actor_id]).fetchone()
    return row[0] if row else f"account {actor_id}"


def _view(con, row, *, today: date | None = None) -> dict:
    """A transcript as the Study tab shows it. Never the text."""
    today = today or now_utc().date()
    code = con.execute(
        "SELECT participant_code FROM study_participants WHERE id = ?", [row[2]]
    ).fetchone()
    due = audio_due(row[3])
    removed = row[13] is not None
    confirmed = row[10] is not None
    return {
        "id": row[0],
        "study_id": row[1],
        "participant_id": row[2],
        "participant_code": code[0] if code else None,
        "interview_date": row[3].isoformat(),
        "size_bytes": row[4],
        "word_count": row[5],
        "sha256": row[6],
        "uploaded_by": _name(con, row[7]),
        "uploaded_at_utc": _iso(row[8]),
        "audio_deleted": confirmed,
        "audio_deleted_by": _name(con, row[9]),
        "audio_deleted_at_utc": _iso(row[10]),
        "statement_version": row[11],
        "audio_due": due.isoformat(),
        "audio_overdue": (not confirmed) and (not removed) and today > due,
        "removed": removed,
        "removed_by": _name(con, row[12]),
        "removed_at_utc": _iso(row[13]),
        "removed_reason": row[14],
    }


def _find(con, transcript_id: int, study_id: str):
    row = con.execute(
        f"SELECT {_COLUMNS} FROM interview_transcripts t WHERE t.id = ? AND t.study_id = ?",
        [transcript_id, study_id],
    ).fetchone()
    if row is None:
        raise LookupError("No such transcript in this study")
    return row


def list_for_study(con, study_id: str, *, today: date | None = None) -> list[dict]:
    """Every upload for the study, oldest first — the standing ones and
    the removed. Metadata only."""
    rows = con.execute(
        f"SELECT {_COLUMNS} FROM interview_transcripts t WHERE t.study_id = ? ORDER BY t.id",
        [study_id],
    ).fetchall()
    return [_view(con, r, today=today) for r in rows]


def filename(view: dict) -> str:
    """The name a download is given: the study, the code and the date —
    never anything the uploader typed."""
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", f"{view['study_id']}-{view['participant_code']}")
    return f"interview-{safe}-{view['interview_date']}.txt"


def upload(
    con,
    *,
    participant: dict,
    content,
    interview_date,
    actor_id: int,
    audio_deleted: bool = False,
) -> dict:
    """Store a participant's transcript. Refused while one stands for
    that participant. With `audio_deleted`, the uploader is also
    confirming `STATEMENT`."""
    text = validate_content(content)
    day = validate_date(interview_date)
    standing = con.execute(
        "SELECT id FROM interview_transcripts WHERE participant_id = ? AND removed_at_utc IS NULL",
        [participant["id"]],
    ).fetchone()
    if standing is not None:
        raise TranscriptConflict(
            "transcript_exists",
            f"{participant['participant_code']} already has a transcript. To replace it, "
            "remove that one first and then upload the new file.",
        )
    raw = text.encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    words = len(text.split())
    at = now_utc()
    con.execute("BEGIN")
    try:
        transcript_id = con.execute("SELECT nextval('interview_transcripts_seq')").fetchone()[0]
        con.execute(
            "INSERT INTO interview_transcripts (id, study_id, participant_id, interview_date, "
            "content, size_bytes, word_count, sha256, uploaded_by, uploaded_at_utc, "
            "audio_deleted_by, audio_deleted_at_utc, statement_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                transcript_id,
                participant["study_id"],
                participant["id"],
                day,
                text,
                len(raw),
                words,
                digest,
                actor_id,
                at,
                actor_id if audio_deleted else None,
                at if audio_deleted else None,
                STATEMENT_VERSION if audio_deleted else None,
            ],
        )
        audit_log.record(
            con,
            action=audit_log.UPLOAD,
            actor_id=actor_id,
            subject=f"interview transcript {participant['participant_code']}",
            study_id=participant["study_id"],
            detail={
                "kind": "interview_transcript",
                "transcript_id": transcript_id,
                "participant_code": participant["participant_code"],
                "interview_date": day.isoformat(),
                "size_bytes": len(raw),
                "words": words,
                "sha256": digest,
                "audio_deletion_confirmed": bool(audio_deleted),
            },
            at=at,
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    logger.info(
        "Interview transcript uploaded: id=%d study=%s participant=%s interview=%s words=%d "
        "bytes=%d sha256=%s audio_deletion_confirmed=%s by actor=%d",
        transcript_id,
        participant["study_id"],
        participant["participant_code"],
        day,
        words,
        len(raw),
        digest,
        bool(audio_deleted),
        actor_id,
    )
    return _view(con, _find(con, transcript_id, participant["study_id"]))


def confirm_audio_deleted(con, *, transcript_id: int, study_id: str, actor_id: int) -> dict:
    """Record that the person signed in has deleted the audio and the
    local copies (`STATEMENT`). Once, and not for a removed transcript."""
    row = _find(con, transcript_id, study_id)
    if row[13] is not None:
        raise TranscriptConflict("removed", "That transcript has been removed.")
    if row[10] is not None:
        raise TranscriptConflict(
            "already_confirmed", "The deletion of the audio has already been confirmed."
        )
    at = now_utc()
    con.execute(
        "UPDATE interview_transcripts SET audio_deleted_by = ?, audio_deleted_at_utc = ?, "
        "statement_version = ? WHERE id = ?",
        [actor_id, at, STATEMENT_VERSION, transcript_id],
    )
    view = _view(con, _find(con, transcript_id, study_id))
    logger.info(
        "Interview audio deletion confirmed: transcript=%d study=%s participant=%s "
        "interview=%s due=%s statement=%s by actor=%d",
        transcript_id,
        study_id,
        view["participant_code"],
        view["interview_date"],
        view["audio_due"],
        STATEMENT_VERSION,
        actor_id,
    )
    return view


def read_for_download(con, *, transcript_id: int, study_id: str, actor_id: int) -> tuple[str, str]:
    """The transcript's text and the name to give the file. Writes the
    audit row first: a download that cannot be logged is not served."""
    row = _find(con, transcript_id, study_id)
    if row[13] is not None:
        raise TranscriptConflict("removed", "That transcript has been removed.")
    view = _view(con, row)
    audit_log.record(
        con,
        action=audit_log.TRANSCRIPT_DOWNLOADED,
        actor_id=actor_id,
        subject=f"interview transcript {view['participant_code']}",
        study_id=study_id,
        detail={
            "kind": "interview_transcript",
            "transcript_id": transcript_id,
            "participant_code": view["participant_code"],
            "size_bytes": view["size_bytes"],
            "sha256": view["sha256"],
        },
    )
    text = con.execute(
        "SELECT content FROM interview_transcripts WHERE id = ?", [transcript_id]
    ).fetchone()[0]
    return filename(view), text


def remove(con, *, transcript_id: int, study_id: str, actor_id: int, reason) -> dict:
    """Take the text out and keep the row. The reason is recorded on the
    row; the audit log gets the act, not the sentence."""
    why = validate_reason(reason)
    row = _find(con, transcript_id, study_id)
    if row[13] is not None:
        raise TranscriptConflict("removed", "That transcript has already been removed.")
    before = _view(con, row)
    at = now_utc()
    con.execute("BEGIN")
    try:
        con.execute(
            "UPDATE interview_transcripts SET content = '', removed_by = ?, removed_at_utc = ?, "
            "removed_reason = ? WHERE id = ?",
            [actor_id, at, why, transcript_id],
        )
        audit_log.record(
            con,
            action=audit_log.UPLOAD_REMOVED,
            actor_id=actor_id,
            subject=f"interview transcript {before['participant_code']}",
            study_id=study_id,
            detail={
                "kind": "interview_transcript",
                "transcript_id": transcript_id,
                "participant_code": before["participant_code"],
                "size_bytes": before["size_bytes"],
                "sha256": before["sha256"],
            },
            at=at,
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    logger.warning(
        "Interview transcript removed: id=%d study=%s participant=%s by actor=%d reason=%r",
        transcript_id,
        study_id,
        before["participant_code"],
        actor_id,
        why,
    )
    return _view(con, _find(con, transcript_id, study_id))
