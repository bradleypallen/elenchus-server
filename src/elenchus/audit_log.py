"""
audit_log.py — who took data out, looked at the names, put a file in, or
signed in, and when.

The study's data management plan says: *logins, exports, views of the
identifier key and uploads will be logged with user and time.* This
module is that log (platform migration `0028`), kept in the platform
database where the administrators can read it (the System tab,
`GET /api/admin/audit-log`) — not in the server journal, which only the
person with access to the machine can read.

What is written, and where from:

- **login** — every session issued. `auth.create_session` and the sign-up
  transaction in `invites.py` are the only two places a session is made,
  and both call `record_login`; `detail.method` says how (`LOGIN_METHODS`).
- **export_made** — written *inside* `study_export.export_study` and
  `research_export.export_research`, not by their callers, so no route or
  script can build an archive without a row.
- **export_downloaded**, **key_downloaded** — written by the download
  routes before the file is sent.
- **register_viewed** — the study roster shows each participant's code
  beside their name: it is the identifier register on screen. The page
  reloads it after every action, so `record_once` writes at most one row
  per person, study and `VIEW_WINDOW_MINUTES`.
- **upload** — a file put on the server through the application: a
  provider usage report, or an interview transcript
  (`interview_transcripts.py`, which also writes
  **transcript_downloaded** and **upload_removed**).

Two rules:

- **An act that takes data out is not done unless its row is written.**
  `record` raises, and the callers above let it: no row, no file. A
  sign-in is the one exception (`record_login` never raises — if the log
  could stop people signing in, a fault in it would lock out the very
  administrator who has to see it); a sign-in that could not be logged is
  an ERROR in the journal and a HIGH alert.
- **Rows are never updated or deleted.** There is no function here that
  does either, and a test refuses one anywhere in the package.

The view of somebody else's dialectic has its own log with reasons
(`content_access.py`); backups have `backup_runs`. This module imports
nothing of the platform at load, so the database layer can call it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import UTC, datetime, timedelta

logger = logging.getLogger(__name__)

LOGIN = "login"
EXPORT_MADE = "export_made"
EXPORT_DOWNLOADED = "export_downloaded"
KEY_DOWNLOADED = "key_downloaded"
REGISTER_VIEWED = "register_viewed"
UPLOAD = "upload"
TRANSCRIPT_DOWNLOADED = "transcript_downloaded"
UPLOAD_REMOVED = "upload_removed"

# action → how a row reads after the person's name.
ACTIONS = {
    LOGIN: "signed in",
    EXPORT_MADE: "made an export",
    EXPORT_DOWNLOADED: "downloaded an export",
    KEY_DOWNLOADED: "downloaded the key from codes to names",
    REGISTER_VIEWED: "looked at the participant register",
    UPLOAD: "uploaded a file",
    TRANSCRIPT_DOWNLOADED: "downloaded an interview transcript",
    UPLOAD_REMOVED: "removed an uploaded file",
}

# The four things the plan names, as the reader filters by them.
GROUPS = {
    "logins": ("Sign-ins", (LOGIN,)),
    "exports": ("Exports", (EXPORT_MADE, EXPORT_DOWNLOADED, TRANSCRIPT_DOWNLOADED)),
    "key_views": ("Views of the key", (KEY_DOWNLOADED, REGISTER_VIEWED)),
    "uploads": ("Uploads", (UPLOAD, UPLOAD_REMOVED)),
}

LOGIN_METHODS = {
    "password": "with a password",
    "magic_link": "with an emailed login link",
    "signup": "on opening the account",
    "study_link": "by a participant link",
    "study_link_resume": "by a participant link, returning to a session",
    "password_change": "session renewed after a password change",
    "direct": "session created on the server itself, not through a sign-in page",
}

# The roster is fetched again after every click; one row an hour per
# person and study says who looked and when without burying the rest.
VIEW_WINDOW_MINUTES = 60

REGISTER_SUBJECT = "participant register"
SERVER_ITSELF = "the server itself"

_COLUMNS = "id, at_utc, actor_id, actor_name, actor_kind, action, subject, study_id, detail"


def now_utc() -> datetime:
    """Naive UTC, as every `at_utc` in this table is."""
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(ts: datetime | None) -> str | None:
    return ts.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z") if ts else None


def file_facts(path: str) -> dict:
    """Size and SHA-256 of a file that is about to leave, so a copy found
    later can be matched to the row that let it out."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return {"size_bytes": os.path.getsize(path), "sha256": digest.hexdigest()}


def _actor_snapshot(con, actor_id: int | None) -> tuple[str | None, str | None]:
    if actor_id is None:
        return None, None
    row = con.execute("SELECT display_name, kind FROM actors WHERE id = ?", [actor_id]).fetchone()
    return (row[0], row[1]) if row else (None, None)


def record(
    con,
    *,
    action: str,
    actor_id: int | None = None,
    subject: str = "",
    study_id: str | None = None,
    detail: dict | None = None,
    at: datetime | None = None,
) -> dict:
    """Write one row and return it. Raises — on an unknown action, or if
    the row cannot be written — so that a caller serving a file serves
    nothing unlogged. `detail` is figures and file names, never content."""
    if action not in ACTIONS:
        raise ValueError(f"Unknown audit action {action!r}")
    name, kind = _actor_snapshot(con, actor_id)
    entry_id = con.execute("SELECT nextval('audit_log_seq')").fetchone()[0]
    payload = json.dumps(detail or {}, sort_keys=True, default=str)
    con.execute(
        "INSERT INTO audit_log (id, at_utc, actor_id, actor_name, actor_kind, action, "
        "subject, study_id, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            entry_id,
            at or now_utc(),
            actor_id,
            name,
            kind,
            action,
            subject or "",
            study_id,
            payload,
        ],
    )
    entry = _entry(
        con.execute(f"SELECT {_COLUMNS} FROM audit_log WHERE id = ?", [entry_id]).fetchone()
    )
    logger.info(
        "Audit: id=%d action=%s actor=%s (%s, %s) subject=%r study=%s detail=%s",
        entry["id"],
        action,
        actor_id,
        name,
        kind,
        subject,
        study_id,
        payload,
    )
    return entry


def record_once(
    con,
    *,
    action: str,
    actor_id: int | None,
    subject: str = "",
    study_id: str | None = None,
    detail: dict | None = None,
    window_minutes: int = VIEW_WINDOW_MINUTES,
    at: datetime | None = None,
) -> dict | None:
    """`record`, unless the same person did the same thing to the same
    subject within the window — then nothing, and None. For a view that
    a page repeats on its own. The caller holds the platform lock, so two
    requests arriving together cannot both find nothing."""
    at = at or now_utc()
    recent = con.execute(
        "SELECT 1 FROM audit_log WHERE action = ? AND actor_id IS NOT DISTINCT FROM ? "
        "AND subject = ? AND study_id IS NOT DISTINCT FROM ? AND at_utc > ? LIMIT 1",
        [action, actor_id, subject or "", study_id, at - timedelta(minutes=window_minutes)],
    ).fetchone()
    if recent is not None:
        return None
    return record(
        con,
        action=action,
        actor_id=actor_id,
        subject=subject,
        study_id=study_id,
        detail=detail,
        at=at,
    )


def record_login(con, *, actor_id: int, method: str = "direct") -> dict | None:
    """The row for a session just issued. Never raises: a fault in the
    log must not be what keeps an administrator out of the system that
    shows it. A sign-in that could not be logged is an ERROR and an alert."""
    try:
        return record(
            con,
            action=LOGIN,
            actor_id=actor_id,
            detail={"method": method if method in LOGIN_METHODS else "direct"},
        )
    except Exception as exc:  # noqa: BLE001 — see the docstring
        logger.exception("A sign-in could not be written to the audit log (actor %s)", actor_id)
        try:
            from . import alerting

            alerting.dispatch(
                alerting.Alert(
                    severity=alerting.Severity.HIGH,
                    category="audit_log.write_failed",
                    subject="A sign-in could not be written to the audit log",
                    body=f"Account {actor_id} signed in ({method}) and the audit log "
                    f"refused the row: {exc}. Other sign-ins may be missing from it too.",
                )
            )
        except Exception:  # noqa: BLE001
            logger.exception("Could not raise the audit_log.write_failed alert")
        return None


def _entry(row) -> dict:
    try:
        detail = json.loads(row[8]) if row[8] else {}
    except ValueError:
        detail = {"unreadable": row[8]}
    entry = {
        "id": row[0],
        "at_utc": _iso(row[1]),
        "actor_id": row[2],
        "actor_name": row[3] or (SERVER_ITSELF if row[2] is None else f"account {row[2]}"),
        "actor_kind": row[4] or "",
        "action": row[5],
        "action_label": ACTIONS.get(row[5], row[5]),
        "subject": row[6] or "",
        "study_id": row[7],
        "detail": detail,
    }
    entry["summary"] = describe(entry)
    return entry


def _size(n) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return ""
    return f"{n / 1e6:.1f} MB" if n >= 1_000_000 else f"{max(1, round(n / 1000))} KB"


def describe(entry: dict) -> str:
    """What the row was about, in words, from `subject` and `detail`."""
    d, action, subject = entry["detail"], entry["action"], entry["subject"]
    if action == LOGIN:
        return LOGIN_METHODS.get(d.get("method"), LOGIN_METHODS["direct"])
    if action == EXPORT_MADE:
        if d.get("kind") == "research":
            what = f"{d.get('accounts', 0)} account(s), {d.get('dialectics', 0)} dialectic(s)"
            if d.get("skipped"):
                what += f", {d['skipped']} skipped"
        elif d.get("kind") == "open_release":
            what = (
                f"open release: the material of {d.get('material_released', 0)} participant(s)"
                f", {d.get('material_in_review', 0)} still in review"
            )
        else:
            what = f"{d.get('sessions_exported', 0)} session(s)"
            if d.get("sessions_failed"):
                what += f", {d['sessions_failed']} failed"
        return f"{subject} — {what}"
    if action in (EXPORT_DOWNLOADED, KEY_DOWNLOADED, TRANSCRIPT_DOWNLOADED, UPLOAD_REMOVED):
        size = _size(d.get("size_bytes"))
        return f"{subject}{' — ' + size if size else ''}"
    if action == REGISTER_VIEWED:
        return f"{d.get('participants', 0)} participant(s), names beside codes"
    if action == UPLOAD:
        extra = (
            d.get("covers")
            or (f"{d['words']} words" if d.get("words") else "")
            or (f"{d['items']} commitment sets" if d.get("items") else "")
        )
        return f"{subject}{' — ' + extra if extra else ''}"
    return subject


def list_entries(
    con, *, limit: int = 200, group: str | None = None, before_id: int | None = None
) -> list[dict]:
    """Newest first. `group` is a key of `GROUPS`; `before_id` pages back."""
    where, params = [], []
    if group is not None:
        if group not in GROUPS:
            raise ValueError(f"Unknown group {group!r}")
        actions = GROUPS[group][1]
        where.append(f"action IN ({', '.join('?' for _ in actions)})")
        params.extend(actions)
    if before_id is not None:
        where.append("id < ?")
        params.append(int(before_id))
    sql = f"SELECT {_COLUMNS} FROM audit_log"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 5000)))
    return [_entry(row) for row in con.execute(sql, params).fetchall()]


def summary(con) -> dict:
    """How many rows there are of each kind, and since when."""
    counts = dict(con.execute("SELECT action, count(*) FROM audit_log GROUP BY action").fetchall())
    first = con.execute("SELECT min(at_utc) FROM audit_log").fetchone()[0]
    return {
        "total": sum(counts.values()),
        "since_utc": _iso(first),
        "groups": [
            {"key": key, "label": label, "count": sum(counts.get(a, 0) for a in actions)}
            for key, (label, actions) in GROUPS.items()
        ],
    }
