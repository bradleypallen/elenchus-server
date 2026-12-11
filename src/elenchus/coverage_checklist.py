"""
coverage_checklist.py — the judges' coverage checklist.

The judges' information letter: "For each text, you complete a short
checklist of points drawn from published documentation on the topic."
The ethics application lists it among what the five judges do — beside
the four ratings, the ranking and the guess.

- **The checklist is the study team's file, never the code's** (`parse`;
  the format is in `docs/study.md`, a practice example in
  `docs/coverage-checklist-example.json`): for each of the study's two
  topics, A and B, a list of points; optionally the answer options (two
  to five labels, in order — by default *not covered* / *covered*) and a
  line of instructions. An upload is a new row with its SHA-256 and its
  audit-log entry in the same transaction; the newest is what judges see.
- **A judge answers it in a pass of its own, after the ratings** (the
  PI's decision, 2026-12-11). A judge who has read the checklist knows
  what "coverage" is supposed to mean, and their four ratings — the
  study's primary outcome — would stop being independent of it. So a
  judge rates and ranks every pair with no checklist in sight; the
  checklist opens only once the study team has said that no more pairs
  will be assigned (`open_pass`: one row in `checklist_passes`, platform
  migration `0039`, written once), and only for a judge whose queue is
  complete. From then on nothing more is assigned in that study and that
  judge's ratings and rankings can no longer be changed. The guess still
  comes last. Each response is stamped with the checklist it answered
  (id, version, SHA-256); every submission is kept and the newest counts.
- **Which topic a text is on** is read from the allocation, not from a
  title someone may have edited: the participant's first topic for their
  first session, the other for their second (`topic_of`).
- A response to an earlier checklist stays on record but does not count
  as answered once the checklist has been replaced (`answered`): the
  judge is shown the new points, unanswered.

Nothing here is ever deleted — the one exception, as everywhere, being a
judge's own responses if they withdraw and ask for their ratings to be
erased (withdrawal.py). The module reads and writes the platform database
only; callers hold the platform lock for `upload` and `record`.
Timestamps are explicit naive UTC.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import UTC, datetime

from . import audit_log
from .db import platform as pdb

logger = logging.getLogger(__name__)

TOPICS = ("A", "B")
DEFAULT_OPTIONS = ("not covered", "covered")
MAX_CONTENT_CHARS = 200_000
MAX_POINTS = 40
MAX_POINT_CHARS = 600
MAX_OPTION_CHARS = 40
_KEY = re.compile(r"^[a-z0-9_]{1,40}$")


class ChecklistError(ValueError):
    """The file, or an answer, is not what it must be; the message says why."""


class ChecklistConflict(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def now_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(ts: datetime | None) -> str | None:
    return ts.isoformat() + "Z" if ts is not None else None


def _text(value, *, where: str, required: bool, limit: int) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ChecklistError(f"{where} must be text{'' if not required else ', and not empty'}.")
    text = " ".join(value.split())
    if len(text) > limit:
        raise ChecklistError(f"{where} is longer than {limit} characters.")
    return text


def parse(content) -> dict:
    """Validate a checklist file's text and return it normalized. Every
    refusal is a sentence the uploader can act on."""
    if not isinstance(content, str) or not content.strip():
        raise ChecklistError("The file is empty.")
    if len(content) > MAX_CONTENT_CHARS:
        raise ChecklistError("The file is too large for a checklist.")
    try:
        raw = json.loads(content)
    except ValueError as e:
        raise ChecklistError(f"The file is not valid JSON: {e}.") from None
    if not isinstance(raw, dict) or not isinstance(raw.get("topics"), dict):
        raise ChecklistError(
            'The file must be a JSON object with "topics": the points for topic "A" and '
            'for topic "B".'
        )
    if set(raw["topics"]) != set(TOPICS):
        raise ChecklistError(
            '"topics" must have exactly the two keys "A" and "B" — the study\'s two topics, as '
            "they are lettered in its setup."
        )
    options = raw.get("options", list(DEFAULT_OPTIONS))
    if not isinstance(options, list) or not 2 <= len(options) <= 5:
        raise ChecklistError(
            '"options" is the list of answers a judge chooses from for each point: two to '
            "five short labels, from least to most covered."
        )
    options = [
        _text(o, where="Each option", required=True, limit=MAX_OPTION_CHARS) for o in options
    ]
    if len(set(options)) != len(options):
        raise ChecklistError("Two options have the same label.")
    topics = {}
    for letter in TOPICS:
        topic = raw["topics"][letter]
        points_raw = topic.get("points") if isinstance(topic, dict) else None
        if not isinstance(points_raw, list) or not points_raw:
            raise ChecklistError(f'Topic {letter} must have a list of "points", and at least one.')
        if len(points_raw) > MAX_POINTS:
            raise ChecklistError(f"Topic {letter} has more than {MAX_POINTS} points.")
        points, keys = [], set()
        for number, point in enumerate(points_raw, 1):
            if not isinstance(point, dict):
                raise ChecklistError(f"Topic {letter}, point {number} is not an object.")
            key = point.get("key")
            if not isinstance(key, str) or not _KEY.match(key):
                raise ChecklistError(
                    f'Topic {letter}, point {number}: "key" is a short name of lower-case '
                    "letters, digits or underscores."
                )
            if key in keys:
                raise ChecklistError(f'Topic {letter} has two points with the key "{key}".')
            keys.add(key)
            points.append(
                {
                    "key": key,
                    "number": number,
                    "text": _text(
                        point.get("text"),
                        where=f"Topic {letter}, point {number}'s text",
                        required=True,
                        limit=MAX_POINT_CHARS,
                    ),
                }
            )
        topics[letter] = {"points": points}
    return {
        "version": _text(raw.get("version"), where='"version"', required=True, limit=40),
        "name": _text(raw.get("name"), where='"name"', required=False, limit=200),
        "instructions": _text(
            raw.get("instructions"), where='"instructions"', required=False, limit=600
        ),
        "options": options,
        "topics": topics,
    }


def canonical(spec: dict) -> str:
    return json.dumps(spec, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


_COLUMNS = "id, study_id, version, sha256, content, uploaded_by, uploaded_at_utc"


def _row(row, *, with_spec: bool = False) -> dict:
    spec = json.loads(row[4])
    out = {
        "id": row[0],
        "study_id": row[1],
        "version": row[2],
        "sha256": row[3],
        "points": {letter: len(spec["topics"][letter]["points"]) for letter in TOPICS},
        "options": spec["options"],
        "uploaded_by": row[5],
        "uploaded_at_utc": row[6],
    }
    if with_spec:
        out["spec"] = spec
    return out


def current(con, study_id: str | None, *, with_spec: bool = False) -> dict | None:
    """The study's checklist: its newest upload, or None."""
    if not study_id:
        return None
    row = con.execute(
        f"SELECT {_COLUMNS} FROM coverage_checklists WHERE study_id = ? ORDER BY id DESC LIMIT 1",
        [study_id],
    ).fetchone()
    return _row(row, with_spec=with_spec) if row else None


def list_all(con, study_id: str, *, with_spec: bool = False) -> list[dict]:
    rows = con.execute(
        f"SELECT {_COLUMNS} FROM coverage_checklists WHERE study_id = ? ORDER BY id", [study_id]
    ).fetchall()
    return [_row(r, with_spec=with_spec) for r in rows]


def upload(con, *, study_id: str, content, actor_id: int) -> dict:
    """Store a checklist for a study. The upload and its audit-log row
    are one transaction: no row, no checklist."""
    if pdb.find_study_config(con, study_id) is None:
        raise LookupError("Study not found")
    spec = parse(content)
    text = canonical(spec)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    before = current(con, study_id)
    if before is not None and before["sha256"] == digest:
        raise ChecklistConflict("unchanged", "That is the checklist this study already has.")
    at = now_utc()
    con.execute("BEGIN")
    try:
        checklist_id = con.execute("SELECT nextval('coverage_checklists_seq')").fetchone()[0]
        con.execute(
            "INSERT INTO coverage_checklists (id, study_id, version, sha256, content, "
            "uploaded_by, uploaded_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [checklist_id, study_id, spec["version"], digest, text, actor_id, at],
        )
        audit_log.record(
            con,
            action=audit_log.UPLOAD,
            actor_id=actor_id,
            subject=f"coverage checklist for {study_id}",
            study_id=study_id,
            detail={
                "kind": "coverage_checklist",
                "coverage_checklist_id": checklist_id,
                "version": spec["version"],
                "items": sum(len(spec["topics"][t]["points"]) for t in TOPICS),
                "size_bytes": len(text.encode("utf-8")),
                "sha256": digest,
                "replaces": before["version"] if before else None,
            },
            at=at,
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    log = logger.info if before is None else logger.warning
    log(
        "Coverage checklist uploaded: study=%s id=%d version=%s points=A:%d/B:%d sha256=%s "
        "by actor=%d%s",
        study_id,
        checklist_id,
        spec["version"],
        len(spec["topics"]["A"]["points"]),
        len(spec["topics"]["B"]["points"]),
        digest,
        actor_id,
        "" if before is None else f" — REPLACES version {before['version']}",
    )
    return current(con, study_id)


# ─── A text's checklist ──────────────────────────────────────────────


def topic_of(con, text: dict) -> str | None:
    """Which of the study's two topics a submitted text is on — from the
    allocation: the participant's first topic in their first session, the
    other in their second. None for a text with no enrolled participant
    behind it."""
    session = pdb.find_study_session(con, text["session_id"]) or {}
    token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
    if token.get("participant_id") is None or token.get("period") not in (1, 2):
        return None
    participant = pdb.find_study_participant(con, token["participant_id"])
    if participant is None or participant.get("first_topic") not in TOPICS:
        return None
    first = participant["first_topic"]
    return first if token["period"] == 1 else ("B" if first == "A" else "A")


def for_text(con, study_id: str, text: dict) -> dict | None:
    """The checklist a judge completes for a text: the study's current
    one, with the points of the text's topic. None if the study has no
    checklist (or the text no topic)."""
    checklist = current(con, study_id, with_spec=True)
    if checklist is None:
        return None
    topic = topic_of(con, text)
    if topic is None:
        return None
    spec = checklist["spec"]
    return {
        "id": checklist["id"],
        "version": checklist["version"],
        "sha256": checklist["sha256"],
        "topic": topic,
        "instructions": spec["instructions"],
        "options": spec["options"],
        "points": spec["topics"][topic]["points"],
    }


def validate_answers(checklist: dict, answers) -> dict:
    """A judge's answers, checked against the checklist: an option for
    every point of the topic and nothing else."""
    keys = [p["key"] for p in checklist["points"]]
    if not isinstance(answers, dict) or set(answers) != set(keys):
        raise ChecklistError(
            "The checklist needs an answer for every point. (If the page has been open a "
            "long time, reload it: the checklist may have changed.)"
        )
    top = len(checklist["options"]) - 1
    for key in keys:
        value = answers[key]
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= top:
            raise ChecklistError("Each point's answer is one of the options offered.")
    return {key: answers[key] for key in keys}


_RESPONSE_COLUMNS = (
    "id, assignment_id, checklist_id, checklist_version, checklist_sha256, topic, answers, "
    "submitted_at_utc"
)
_RESPONSE_KEYS = [c.strip() for c in _RESPONSE_COLUMNS.split(",")]


def _response(row) -> dict:
    out = dict(zip(_RESPONSE_KEYS, row, strict=True))
    out["answers"] = json.loads(out["answers"])
    return out


def record(con, *, assignment_id: int, checklist: dict, answers: dict) -> int:
    """Store a judge's (validated) answers for a text."""
    response_id = con.execute("SELECT nextval('text_checklist_responses_seq')").fetchone()[0]
    con.execute(
        "INSERT INTO text_checklist_responses (id, assignment_id, checklist_id, "
        "checklist_version, checklist_sha256, topic, answers, submitted_at_utc) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            response_id,
            assignment_id,
            checklist["id"],
            checklist["version"],
            checklist["sha256"],
            checklist["topic"],
            json.dumps(answers, sort_keys=True),
            now_utc(),
        ],
    )
    return response_id


def list_for_assignment(con, assignment_id: int) -> list[dict]:
    """Every checklist a judge submitted for a text, oldest first."""
    rows = con.execute(
        f"SELECT {_RESPONSE_COLUMNS} FROM text_checklist_responses WHERE assignment_id = ? "
        "ORDER BY id",
        [assignment_id],
    ).fetchall()
    return [_response(r) for r in rows]


def latest(con, assignment_id: int) -> dict | None:
    rows = list_for_assignment(con, assignment_id)
    return rows[-1] if rows else None


def answered(con, assignment_id: int, checklist: dict | None) -> dict | None:
    """The judge's answers to **this** checklist for a text, or None —
    an answer to a checklist since replaced does not count."""
    if checklist is None:
        return None
    response = latest(con, assignment_id)
    if response is None or response["checklist_sha256"] != checklist["sha256"]:
        return None
    return response["answers"]


def judge_view(con, assignment_id: int | None, checklist: dict | None) -> dict | None:
    """What a judge is shown for a text: the points, the options, and
    their own answers so far. Nothing that says which study or checklist
    row it is."""
    if checklist is None:
        return None
    return {
        "instructions": checklist["instructions"],
        "options": checklist["options"],
        "points": checklist["points"],
        "answers": answered(con, assignment_id, checklist) if assignment_id else None,
    }


def export_responses(con, assignment_id: int) -> list[dict]:
    return [
        {
            "checklist_version": r["checklist_version"],
            "checklist_sha256": r["checklist_sha256"],
            "topic": r["topic"],
            "answers": r["answers"],
            "submitted_at_utc": _iso(r["submitted_at_utc"]),
        }
        for r in list_for_assignment(con, assignment_id)
    ]


def pass_opening(con, study_id: str | None) -> dict | None:
    """When, and by whom, a study's checklist pass was opened — or None."""
    if not study_id:
        return None
    row = con.execute(
        "SELECT opened_by, opened_at_utc FROM checklist_passes WHERE study_id = ?", [study_id]
    ).fetchone()
    return {"opened_by": row[0], "opened_at_utc": row[1]} if row else None


def open_pass(con, *, study_id: str, actor_id: int) -> dict:
    """Say that no more pairs will be assigned in a study, and so open
    its checklist pass. Once, and not undone: a judge who has seen the
    checklist cannot rate a new text as if they had not."""
    if pdb.find_study_config(con, study_id) is None:
        raise LookupError("Study not found")
    if current(con, study_id) is None:
        raise ChecklistConflict(
            "no_checklist", "This study has no coverage checklist: upload it first."
        )
    if pass_opening(con, study_id) is not None:
        raise ChecklistConflict("already_open", "The checklist pass is already open.")
    con.execute(
        "INSERT INTO checklist_passes (study_id, opened_by, opened_at_utc) VALUES (?, ?, ?)",
        [study_id, actor_id, now_utc()],
    )
    logger.warning(
        "Checklist pass opened: study=%s by actor=%d — no more pairs are assigned in it",
        study_id,
        actor_id,
    )
    return pass_opening(con, study_id)


def summary(con, study_id: str) -> dict:
    """The Judging tab's line about the checklist."""
    checklist = current(con, study_id)
    opening = pass_opening(con, study_id)
    names = {
        r[0]: r[1] or "" for r in con.execute("SELECT id, display_name FROM actors").fetchall()
    }
    pass_view = (
        {
            "opened_by": names.get(opening["opened_by"], ""),
            "opened_at_utc": _iso(opening["opened_at_utc"]),
        }
        if opening
        else None
    )
    if checklist is None:
        return {"study_id": study_id, "checklist": None, "pass": pass_view}
    return {
        "study_id": study_id,
        "checklist": {
            "version": checklist["version"],
            "sha256": checklist["sha256"],
            "points": checklist["points"],
            "options": checklist["options"],
            "uploaded_by": names.get(checklist["uploaded_by"], ""),
            "uploaded_at_utc": _iso(checklist["uploaded_at_utc"]),
            "earlier_versions": len(list_all(con, study_id)) - 1,
        },
        "pass": pass_view,
    }
