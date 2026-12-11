"""
participant_page.py — one personal link per participant.

The study's design constraint is that running it must ask no more of the
session administrator than it has to. Sending a participant a link for
the consent form, another for each session and, later, another for the
review of their own material — and answering the mail when one of them
is opened too early — is exactly the kind of thing that should not need
a person. So each participant has **a page of their own** behind one
unguessable link (`/?p=<token>`, table `participant_pages`, platform
migration `0033`), sent once:

- **Consent.** If the study has a consent form and theirs is not in, the
  page is the form (consent.py). Once it is in, the page shows what they
  agreed to — their copy.
- **Sessions.** Each of their two sessions, by number only — **never the
  topic or the condition, which they must not learn before the session**
  — with a button to start it when it is open, to continue it when it is
  under way, and otherwise the reason it is not open: not scheduled yet,
  the consent form first, session 1 first, or the time from which it
  opens. Starting a session hands the browser that session's own link,
  so everything behind it is as it was.

The page needs no account and sets no session. It says nothing about the
participant that they did not type on it: not the name they were
enrolled under, not their code. The token is made at enrolment
(`ensure`) and never changes — asking for consent again does not move
anyone's page. Session links and consent links go on working on their
own; this is the one link the administrator needs to send.

The module reads and writes the platform database only; callers hold the
platform lock for `ensure`. Timestamps are explicit naive UTC.
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime

from . import consent, material_review, withdrawal
from .db import platform as pdb

logger = logging.getLogger(__name__)


def now_utc() -> datetime:
    """Naive UTC, as `created_at_utc` is."""
    return datetime.now(UTC).replace(tzinfo=None)


def token_for(con, participant_id: int) -> str | None:
    """A participant's page token, or None if they have none yet."""
    row = con.execute(
        "SELECT token FROM participant_pages WHERE participant_id = ?", [participant_id]
    ).fetchone()
    return row[0] if row else None


def ensure(con, *, participant: dict, actor_id: int | None) -> str:
    """The participant's page token, made if they have none. Idempotent:
    a page, once made, keeps its address."""
    existing = token_for(con, participant["id"])
    if existing is not None:
        return existing
    token = secrets.token_urlsafe(32)
    con.execute(
        "INSERT INTO participant_pages (participant_id, token, created_by, created_at_utc) "
        "VALUES (?, ?, ?, ?)",
        [participant["id"], token, actor_id, now_utc()],
    )
    logger.info(
        "Participant page made: study=%s participant=%s by actor=%s",
        participant["study_id"],
        participant["participant_code"],
        actor_id,
    )
    return token


def participant_for(con, token: str) -> dict:
    """The participant a page token belongs to. LookupError if nobody's."""
    row = (
        con.execute(
            "SELECT participant_id FROM participant_pages WHERE token = ?", [token]
        ).fetchone()
        if token
        else None
    )
    participant = pdb.find_study_participant(con, row[0]) if row else None
    if participant is None:
        raise LookupError("Participant page not found")
    return participant


def _session_entry(con, participant: dict, period: int) -> dict:
    """Where one of a participant's two sessions stands, as their page
    shows it. Carries the session's own link only when there is something
    to do with it — start it, or continue it."""
    entry = {"period": period, "state": "not_scheduled"}
    if participant.get("revealed_at") is None:
        return entry
    token = pdb.find_participant_period_token(con, participant["id"], period)
    if token is None:
        return entry
    status = token["status"]
    if status == "scheduled":
        if consent.missing(con, participant["study_id"], participant["id"]):
            return {**entry, "state": "needs_consent"}
        gate = pdb.second_session_gate(con, token)
        if gate is not None:
            return {
                **entry,
                "state": "waiting",
                "reason": gate["reason"],
                "opens_at": gate["opens_at"].isoformat() if gate.get("opens_at") else None,
            }
        return {**entry, "state": "ready", "start": token["token"]}
    if status == "active":
        live = pdb.find_live_session_for_actor(con, token["actor_id"])
        if live is not None:
            return {**entry, "state": "in_progress", "start": token["token"]}
        return {**entry, "state": "done"}
    return {**entry, "state": "unavailable"}


def view(con, token: str) -> dict:
    """What a participant's page shows. Nothing about them that they did
    not type here; nothing about their sessions but the number and
    whether each is open."""
    participant = participant_for(con, token)
    gone = withdrawal.participant_state(con, participant["id"])
    if gone is not None:
        # They have withdrawn: the page says so, and offers nothing more.
        # Whether their data was kept or erased is theirs to know.
        return {
            "withdrawn": {"data": gone["data"]},
            "consent": {"state": "not_required"},
            "sessions": [],
            "all_done": False,
            "material": None,
        }
    sessions = [_session_entry(con, participant, period) for period in (1, 2)]
    return {
        "withdrawn": None,
        "consent": consent.page_view(con, participant),
        "sessions": sessions,
        "all_done": all(s["state"] == "done" for s in sessions),
        # Their review of their own material before open release: where
        # it stands. The material itself is its own request.
        "material": material_review.summary(con, participant),
    }
