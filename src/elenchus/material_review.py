"""
material_review.py — a participant's review of their own material before
anything of theirs is released openly.

The information letter: "Before anything of yours is released, we send
you your own material. You then have 14 days to ask us to remove passages
or to withhold any item entirely. On the consent form you choose whether
your texts, transcripts and record of claims and tensions may be released
openly; you can take part either way."

How that is done here, so that it asks nothing of the session
administrator:

- **The review opens by itself when the participant's last session ends**
  (the PI's decision, 2026-12-11) — `ensure_open`, called where a session
  closes and where a consent is given — for a participant who ticked the
  consent form's open-publication statement and has not withdrawn. A row
  in `material_reviews` records when; it closes 14 days later (`WINDOW_DAYS`)
  and that date is never moved.
- **The material is on the participant's own page** (participant_page.py):
  each of their finished **texts**, the **transcript** of each session's
  exchanges with the model, and — for the structured session — the
  **record of claims and tensions** and its **move log**: every claim,
  denial, retraction and tension in the order it happened (the data
  management plan publishes the record "with its move log", so it is
  theirs to look over too). These are the *items*.
- **The participant asks by doing**: each item can be withheld entirely,
  and each is shown in *passages* — a sentence of a text or of a message,
  a claim, a tension — any of which can be marked for removal. Passages
  are cut by the server (`split_units`), so what is marked is a position
  in a fixed list, stored with the SHA-256 of the passage it meant. Every
  save is kept; the newest counts; changes stop when the window closes.
- **Nothing of theirs is releasable until the window has closed** — or
  they have said they are finished (`releasable`). The release build
  (open_release.py) applies the choices with `apply`: a withheld item is
  left out, a removed passage is replaced by `REMOVED_MARK`, and an item
  whose passages no longer match what was marked is left out whole — a
  mismatch never releases more than was agreed.

The staff see where each review stands and how many items and passages
are affected — never which, and never the content. The participant sees
nothing here about anyone else.

The module reads and writes the platform database only; the caller reads
the per-session databases and hands the material in (`build_items`), and
holds the platform lock for `ensure_open` and `submit`. Nothing is ever
deleted or updated. Timestamps are explicit naive UTC.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import UTC, datetime, timedelta

from . import consent, withdrawal
from .db import platform as pdb

logger = logging.getLogger(__name__)

WINDOW_DAYS = 14
REMOVED_MARK = "[removed at the participant's request]"
KIND_TEXT = "text"
KIND_TRANSCRIPT = "transcript"
KIND_RECORD = "record"
KIND_MOVES = "moves"
STRUCTURED_CONDITION = "elenchus"
_OVER = ("complete", "interrupted", "expired")

STATE_NOT_CONSENTED = "not_consented"  # did not tick open publication: nothing is released
STATE_WITHDRAWN = "withdrawn"  # nothing of theirs is released
STATE_NOT_YET = "not_yet"  # a session is still to come
STATE_NOT_OPENED = "not_opened"  # everything is over, and no review was opened
STATE_OPEN = "open"
STATE_CLOSED = "closed"


class ReviewError(ValueError):
    """What was submitted cannot be taken; the message says why."""


class ReviewConflict(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def now_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(ts: datetime | None) -> str | None:
    return ts.isoformat() + "Z" if ts is not None else None


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ─── Passages ────────────────────────────────────────────────────────

_SPLIT = re.compile(r"(?<=[.!?…])[\"')\]]*\s+|\n+")


def split_units(text: str) -> list[str]:
    """Cut a text into passages — sentences, and lines — such that
    putting them back together gives the text exactly. Each passage keeps
    the white space that follows it."""
    units, start = [], 0
    for match in _SPLIT.finditer(text or ""):
        if match.end() > start:
            units.append(text[start : match.end()])
            start = match.end()
    if text and start < len(text):
        units.append(text[start:])
    return [u for u in units if u]


def _join(values) -> str:
    return "; ".join(str(v) for v in values) or "—"


def record_units(record: dict) -> list[dict]:
    """The record of claims and tensions from the structured session, as
    passages: each commitment, each denial, each tension. `ref` names
    what a passage is about — the claim's own words, or the tension's
    number — so the page can strike the same thing out of the move log."""
    units = []

    def add(group: str, text: str, ref: str) -> None:
        units.append({"group": group, "text": text, "ref": ref})

    for atom in record.get("commitments") or []:
        add("What you committed to", str(atom), str(atom))
    for atom in record.get("denials") or []:
        add("What you denied", str(atom), str(atom))
    for group, key in (
        ("Tensions you accepted", "implications"),
        ("Tensions you contested", "contested"),
        ("Tensions left open", "open"),
    ):
        for t in record.get(key) or []:
            text = f"{_join(t.get('gamma') or [])}  ⟶  {_join(t.get('delta') or [])}"
            if t.get("reason"):
                text += f"  ({t['reason']})"
            add(group, text, f"tension:{t.get('id')}" if key != "implications" else "")
    return units


_MOVE_WORDS = {
    "COMMIT": "Committed to",
    "DENY": "Denied",
    "RETRACT": "Took back",
    "INTRODUCE_BEARER": "Introduced",
}
_TENSION_WORDS = {
    "PROPOSE_TENSION": "A tension was raised",
    "ACCEPT_TENSION": "Accepted the tension",
    "CONTEST_TENSION": "Contested the tension",
}
_SOURCE_WORDS = {
    "opponent": "from the exchange",
    "ui": "by your own click",
    "text": "from a change to your draft",
    "direct": "",
}


def move_units(events: list[dict]) -> list[dict]:
    """The move log of the structured session, as passages: one per move
    that changed the record, in the order it happened."""
    units, number = [], 0
    for event in events or []:
        if event.get("outcome") != "applied":
            continue
        kind, payload = event.get("event_type"), event.get("payload") or {}
        if kind in _MOVE_WORDS:
            text, ref = (
                f"{_MOVE_WORDS[kind]}: {payload.get('proposition', '')}",
                str(payload.get("proposition", "")),
            )
        elif kind in _TENSION_WORDS:
            ref = f"tension:{payload.get('tension_id')}"
            text = f"{_TENSION_WORDS[kind]} no. {payload.get('tension_id')}"
            if payload.get("gamma") or payload.get("delta"):
                text += f": {_join(payload.get('gamma') or [])}  ⟶  {_join(payload.get('delta') or [])}"
            if payload.get("reason"):
                text += f"  ({payload['reason']})"
        else:
            text, ref = f"{str(kind).replace('_', ' ').capitalize()}", ""
        number += 1
        where = _SOURCE_WORDS.get(event.get("source"), "")
        units.append(
            {
                "group": "",
                "text": f"{number}. {text}" + (f" — {where}" if where else ""),
                "ref": ref,
            }
        )
    return units


def _sessions(con, participant: dict) -> list[dict]:
    """A participant's two sessions as far as they exist: period, the
    token, the session row, the submitted text."""
    out = []
    for period in (1, 2):
        token = pdb.find_participant_period_token(con, participant["id"], period)
        session = (
            pdb.find_study_session(con, token["session_id"])
            if token and token.get("session_id")
            else None
        )
        text = pdb.find_study_text_for_session(con, session["id"]) if session else None
        out.append({"period": period, "token": token, "session": session, "text": text})
    return out


def build_items(con, participant: dict, *, load_base) -> list[dict]:
    """A participant's material, item by item, each cut into passages.
    `load_base(base_id)` returns `{"conversation": [...], "record": {...}}`
    read from that session's own database, or None if it is not there."""
    items = []
    for entry in _sessions(con, participant):
        session, text, period = entry["session"], entry["text"], entry["period"]
        if session is None:
            continue
        if text is not None and text["content"]:
            items.append(
                {
                    "key": f"s{period}.{KIND_TEXT}",
                    "kind": KIND_TEXT,
                    "period": period,
                    "title": f"Session {period} — your finished text",
                    "units": [{"group": "", "text": u} for u in split_units(text["content"])],
                }
            )
        material = load_base(session["base_id"]) if session.get("base_id") else None
        if material is None:
            continue
        turns = []
        for number, message in enumerate(material.get("conversation") or [], 1):
            speaker = "You" if message.get("role") == "user" else "The language model"
            for unit in split_units(message.get("content") or ""):
                turns.append({"group": f"{number}. {speaker}", "text": unit})
        if turns:
            items.append(
                {
                    "key": f"s{period}.{KIND_TRANSCRIPT}",
                    "kind": KIND_TRANSCRIPT,
                    "period": period,
                    "title": f"Session {period} — your exchanges with the language model",
                    "units": turns,
                }
            )
        if session.get("condition") == STRUCTURED_CONDITION:
            claims = record_units(material.get("record") or {})
            if claims:
                items.append(
                    {
                        "key": f"s{period}.{KIND_RECORD}",
                        "kind": KIND_RECORD,
                        "period": period,
                        "title": f"Session {period} — the record of your claims and tensions",
                        "units": claims,
                    }
                )
            moves = move_units(material.get("events") or [])
            if moves:
                items.append(
                    {
                        "key": f"s{period}.{KIND_MOVES}",
                        "kind": KIND_MOVES,
                        "period": period,
                        "title": f"Session {period} — the order in which you made those claims "
                        "(the move log)",
                        "units": moves,
                    }
                )
    return items


# ─── Whether, and when ───────────────────────────────────────────────


def _sessions_over(con, participant: dict) -> bool:
    """No session of theirs is still to come, and at least one was held."""
    held = False
    for entry in _sessions(con, participant):
        token, session = entry["token"], entry["session"]
        if session is not None:
            if session["state"] not in _OVER:
                return False
            held = True
        elif token is not None and token["status"] == "scheduled":
            return False
    return held and participant.get("revealed_at") is not None


def find(con, participant_id: int) -> dict | None:
    row = con.execute(
        "SELECT participant_id, study_id, opened_at_utc, closes_at_utc, opened_by "
        "FROM material_reviews WHERE participant_id = ?",
        [participant_id],
    ).fetchone()
    if row is None:
        return None
    return dict(
        zip(
            ("participant_id", "study_id", "opened_at_utc", "closes_at_utc", "opened_by"),
            row,
            strict=True,
        )
    )


def _agreed_to_release(con, participant: dict) -> bool:
    return consent.release_choices(con, participant).get("open_publication") is True


def state_of(con, participant: dict, *, now: datetime | None = None) -> str:
    if withdrawal.is_withdrawn(con, participant["id"]):
        return STATE_WITHDRAWN
    if not _agreed_to_release(con, participant):
        return STATE_NOT_CONSENTED
    review = find(con, participant["id"])
    if review is None:
        return STATE_NOT_OPENED if _sessions_over(con, participant) else STATE_NOT_YET
    return STATE_OPEN if (now or now_utc()) < review["closes_at_utc"] else STATE_CLOSED


def ensure_open(con, participant: dict, *, actor_id: int | None = None) -> dict | None:
    """Open the participant's review if it is due and not open yet: they
    agreed to open publication, have not withdrawn, and have no session
    still to come. Idempotent; returns the review, or None if not due."""
    existing = find(con, participant["id"])
    if existing is not None:
        return existing
    if state_of(con, participant) != STATE_NOT_OPENED:
        return None
    opened = now_utc()
    con.execute(
        "INSERT INTO material_reviews (participant_id, study_id, opened_at_utc, closes_at_utc, "
        "opened_by) VALUES (?, ?, ?, ?, ?)",
        [
            participant["id"],
            participant["study_id"],
            opened,
            opened + timedelta(days=WINDOW_DAYS),
            actor_id,
        ],
    )
    logger.info(
        "Material review opened: study=%s participant=%s closes=%s by=%s",
        participant["study_id"],
        participant["participant_code"],
        (opened + timedelta(days=WINDOW_DAYS)).isoformat(),
        actor_id if actor_id is not None else "the platform, at the end of their last session",
    )
    return find(con, participant["id"])


# ─── What the participant asked for ──────────────────────────────────


def latest_choices(con, participant_id: int) -> dict | None:
    row = con.execute(
        "SELECT id, submitted_at_utc, choices, finished FROM material_review_choices "
        "WHERE participant_id = ? ORDER BY id DESC LIMIT 1",
        [participant_id],
    ).fetchone()
    if row is None:
        return None
    return {
        "id": row[0],
        "submitted_at_utc": row[1],
        **json.loads(row[2]),
        "finished": bool(row[3]),
    }


def validate_choices(items: list[dict], payload) -> dict:
    """What a participant submitted, checked against their material:
    items to withhold, and passages to remove by position. Each removed
    passage is stored with the SHA-256 of its text."""
    if not isinstance(payload, dict):
        raise ReviewError("The page on your screen is out of date: please reload it.")
    by_key = {item["key"]: item for item in items}
    withheld = payload.get("withheld") or []
    removed = payload.get("removed") or {}
    if (
        not isinstance(withheld, list)
        or not isinstance(removed, dict)
        or any(k not in by_key for k in withheld)
        or any(k not in by_key for k in removed)
    ):
        raise ReviewError("The page on your screen is out of date: please reload it.")
    out_removed = {}
    for key, positions in removed.items():
        units = by_key[key]["units"]
        if not isinstance(positions, list) or any(
            isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(units)
            for i in positions
        ):
            raise ReviewError("The page on your screen is out of date: please reload it.")
        if positions and key not in withheld:
            out_removed[key] = [
                {"i": i, "sha256": _sha(units[i]["text"])} for i in sorted(set(positions))
            ]
    return {"withheld": sorted(set(withheld)), "removed": out_removed}


def submit(con, participant: dict, items: list[dict], payload) -> dict:
    """Store a participant's choices. Only while their review is open."""
    state = state_of(con, participant)
    if state == STATE_CLOSED:
        raise ReviewConflict(
            "closed",
            "The 14 days for changes have passed. If something still has to come out, write "
            "to the study team as soon as you can.",
        )
    if state != STATE_OPEN:
        raise ReviewConflict("not_open", "There is nothing to review at the moment.")
    choices = validate_choices(items, payload)
    finished = payload.get("finished") is True
    con.execute(
        "INSERT INTO material_review_choices (participant_id, submitted_at_utc, choices, "
        "finished) VALUES (?, ?, ?, ?)",
        [participant["id"], now_utc(), json.dumps(choices, sort_keys=True), finished],
    )
    logger.info(
        "Material review saved: study=%s participant=%s withheld=%d passages_removed=%d "
        "finished=%s",
        participant["study_id"],
        participant["participant_code"],
        len(choices["withheld"]),
        sum(len(v) for v in choices["removed"].values()),
        finished,
    )
    return latest_choices(con, participant["id"])


def releasable(con, participant: dict, *, now: datetime | None = None) -> bool:
    """Whether the participant's material may go into an open release:
    their review has closed, or they have said they are finished."""
    state = state_of(con, participant, now=now)
    if state == STATE_CLOSED:
        return True
    choices = latest_choices(con, participant["id"])
    return state == STATE_OPEN and bool(choices and choices["finished"])


def apply(items: list[dict], choices: dict | None) -> tuple[list[dict], list[str]]:
    """The material as it may be released: withheld items left out,
    removed passages replaced by `REMOVED_MARK`. An item whose passages
    do not match what was marked is left out whole and named in the
    second value — a mismatch never releases more than was agreed."""
    choices = choices or {"withheld": [], "removed": {}}
    released, mismatched = [], []
    for item in items:
        if item["key"] in choices["withheld"]:
            continue
        marks = {m["i"]: m["sha256"] for m in choices["removed"].get(item["key"], [])}
        units = item["units"]
        if any(i >= len(units) or _sha(units[i]["text"]) != sha for i, sha in marks.items()):
            mismatched.append(item["key"])
            continue
        released.append(
            {
                **item,
                "units": [
                    (
                        # The mark takes the passage's place, and keeps the
                        # white space that followed it, so the rest reads on.
                        {
                            **u,
                            "text": REMOVED_MARK + u["text"][len(u["text"].rstrip()) :],
                            "removed": True,
                        }
                        if i in marks
                        else u
                    )
                    for i, u in enumerate(units)
                ],
                "passages_removed": len(marks),
            }
        )
    return released, mismatched


# ─── Views ───────────────────────────────────────────────────────────


def summary(con, participant: dict) -> dict:
    """Where a participant's review stands — for their page's first
    screen and for the roster. No content, and nothing that says which
    items or passages."""
    state = state_of(con, participant)
    review = find(con, participant["id"])
    choices = latest_choices(con, participant["id"]) if review else None
    return {
        "state": state,
        "opened_at_utc": _iso(review["opened_at_utc"]) if review else None,
        "closes_at_utc": _iso(review["closes_at_utc"]) if review else None,
        "saved_at_utc": _iso(choices["submitted_at_utc"]) if choices else None,
        "finished": bool(choices and choices["finished"]),
        "items_withheld": len(choices["withheld"]) if choices else 0,
        "passages_removed": (sum(len(v) for v in choices["removed"].values()) if choices else 0),
        "releasable": releasable(con, participant),
        "window_days": WINDOW_DAYS,
    }


def page_view(con, participant: dict, items: list[dict]) -> dict:
    """The participant's own view: their material in passages, and what
    they have asked for so far."""
    choices = latest_choices(con, participant["id"])
    return {
        **summary(con, participant),
        "removed_mark": REMOVED_MARK,
        "items": [
            {
                "key": item["key"],
                "title": item["title"],
                "kind": item["kind"],
                # `ref` lets the page strike a claim out of the move log
                # when it is struck out of the record, and back again.
                "units": [
                    {"group": u["group"], "text": u["text"], "ref": u.get("ref", "")}
                    for u in item["units"]
                ],
            }
            for item in items
        ],
        "withheld": choices["withheld"] if choices else [],
        "removed": (
            {k: [m["i"] for m in v] for k, v in choices["removed"].items()} if choices else {}
        ),
    }
