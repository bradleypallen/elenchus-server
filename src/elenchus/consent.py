"""
consent.py — the consent form a participant completes before a first session.

The study's approved procedure: "Before the first session the participant
completes an electronic consent form. No session takes place without it,
and the completed form is stored with its version and date." And two of
the form's statements are *choices* that decide what happens to a
participant's material — whether their texts and transcripts may be
published openly, whether their interview may be quoted — so a consent
has to be data the release can be built from, not a picture of a form.

- **The form is the study team's file** (`upload_form`, table
  `consent_forms`): a JSON document with a version and date, numbered
  statements grouped in sections — each *required to take part* or a
  *choice* — and the researcher's statement. Its wording is the approved
  form's, so it is uploaded, not written into the code; an upload is in
  the audit log; a new upload is a new row and the newest is what people
  are shown. A choice that the platform acts on is tagged with a `use`
  (`USES`): `open_publication`, `interview_quotations`, `future_contact`.
- **A participant is asked through a personal link** (`issue_link`, table
  `consent_records`, `/?consent=<token>`). The page needs no account and
  sets no session: it shows the form, takes a tick per statement and the
  **typed name that stands for a signature**, and stores them with the
  form's version and the time (`give`). Every required statement must be
  ticked; the choices may be left. Opened again, the link shows what was
  agreed — the participant's copy.
- **No consent, no session.** A study that has a consent form does not
  schedule a participant's first session (`server.admin_schedule_participant`)
  and does not open a session link for the first time
  (`server.consume_participant_token`) until the participant's standing
  consent is given (`missing`). A study with no form is not gated; nor is
  a hand-issued test link, which has no participant behind it.
- **The researcher's statement** — "I have informed the participant…" —
  is added to the record by a member of staff, by name (`researcher_statement`).
  It gates nothing; the roster shows it missing until it is there.
- **Asking again** (`issue_link` on someone who has consented, with a
  reason) sets the standing consent aside until the participant completes
  the form again — for a changed form, or a changed answer. The newest
  row is the standing one; every earlier row is kept.

The typed name identifies the person. Records are read by the study's
staff from the roster, and are **in no export**: the export's
`participants.json` carries, under the code, whether consent was given,
under which version and when, and the two choices that govern release
(`release_choices`). Nothing is ever deleted.

The module reads and writes the platform database only; callers hold the
platform lock. Timestamps are explicit naive UTC.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
from datetime import UTC, date, datetime

from . import audit_log
from .db import platform as pdb

logger = logging.getLogger(__name__)

AUDIENCE = "participant"
# A study has one form per audience. The judges' form is uploaded the same
# way — its file says `"audience": "judge"` — and is completed by a judge
# in the application before rating (judge_consent.py).
AUDIENCE_JUDGE = "judge"
AUDIENCES = (AUDIENCE, AUDIENCE_JUDGE)
# Choices the platform acts on. A form tags a statement with one of these.
USES = ("open_publication", "interview_quotations", "future_contact")
# The two that decide what leaves in a release; the only ones an export carries.
RELEASE_USES = ("open_publication", "interview_quotations")
# What a choice on the judges' form can be acted on.
JUDGE_USES = ("named_acknowledgement",)
USES_BY_AUDIENCE = {AUDIENCE: USES, AUDIENCE_JUDGE: JUDGE_USES}

MAX_CONTENT_CHARS = 200_000
MAX_STATEMENTS = 40
MAX_TEXT_CHARS = 2000
TYPED_NAME_MIN = 2
TYPED_NAME_MAX = 200
REASON_MIN_CHARS = 10
_KEY = re.compile(r"^[a-z0-9_]{1,40}$")

STATUS_REQUESTED = "requested"
STATUS_GIVEN = "given"


class ConsentError(ValueError):
    """A request refused, with a sentence for the person at the screen (422)."""


class ConsentConflict(Exception):
    """The request does not fit the state of things (409)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def now_utc() -> datetime:
    """Naive UTC, as every `*_at_utc` here is."""
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(ts: datetime | None) -> str | None:
    return ts.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z") if ts else None


# ─── The form ────────────────────────────────────────────────────────


def _text(value, *, where: str, required: bool, limit: int = MAX_TEXT_CHARS) -> str:
    if value is None and not required:
        return ""
    text = value.strip() if isinstance(value, str) else ""
    if (required and not text) or len(text) > limit:
        raise ConsentError(
            f"{where} must be text" + (", and may not be empty" if required else "") + "."
        )
    return text


def parse_form(content) -> dict:
    """Validate a consent form file's text and return it normalized, with
    the statements numbered in the order they appear. Every refusal is a
    sentence the uploader can act on."""
    if not isinstance(content, str) or not content.strip():
        raise ConsentError("The file is empty.")
    if len(content) > MAX_CONTENT_CHARS:
        raise ConsentError("The file is too large for a consent form.")
    try:
        raw = json.loads(content)
    except ValueError as e:
        raise ConsentError(f"The file is not valid JSON: {e}.") from None
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("sections"), list)
        or not raw["sections"]
    ):
        raise ConsentError('The file must be a JSON object with a list of "sections".')
    audience = raw.get("audience", AUDIENCE)
    if audience not in AUDIENCES:
        raise ConsentError(
            f'"audience" says whose form this is: one of {", ".join(AUDIENCES)} — or left out, '
            "for the participants' form."
        )
    allowed_uses = USES_BY_AUDIENCE[audience]
    version = _text(raw.get("version"), where='"version"', required=True, limit=40)
    try:
        form_date = date.fromisoformat(str(raw.get("date") or ""))
    except ValueError:
        raise ConsentError('"date" is the date of the form, as YYYY-MM-DD.') from None
    sections, keys, uses, number = [], set(), set(), 0
    for s_index, section in enumerate(raw["sections"], 1):
        if not isinstance(section, dict) or not isinstance(section.get("statements"), list):
            raise ConsentError(f'Section {s_index} must have a list of "statements".')
        statements = []
        for statement in section["statements"]:
            number += 1
            if number > MAX_STATEMENTS:
                raise ConsentError(f"A consent form has at most {MAX_STATEMENTS} statements.")
            if not isinstance(statement, dict):
                raise ConsentError(f"Statement {number} is not an object.")
            key = statement.get("key")
            if not isinstance(key, str) or not _KEY.match(key):
                raise ConsentError(
                    f'Statement {number}: "key" is a short name of lower-case letters, digits '
                    "or underscores."
                )
            if key in keys:
                raise ConsentError(f'Two statements have the key "{key}".')
            keys.add(key)
            if not isinstance(statement.get("required"), bool):
                raise ConsentError(
                    f'Statement {number}: "required" must be true (required to take part) or '
                    "false (the participant's choice)."
                )
            use = statement.get("use")
            if use is not None:
                if use not in allowed_uses:
                    raise ConsentError(
                        f'Statement {number}: "use" must be one of {", ".join(allowed_uses)} '
                        "— or left out."
                    )
                if statement["required"]:
                    raise ConsentError(
                        f'Statement {number}: a statement with a "use" is a choice, so it '
                        "cannot be required."
                    )
                if use in uses:
                    raise ConsentError(f'Two statements have the use "{use}".')
                uses.add(use)
            statements.append(
                {
                    "key": key,
                    "number": number,
                    "required": statement["required"],
                    "use": use,
                    "text": _text(
                        statement.get("text"), where=f"Statement {number}'s text", required=True
                    ),
                }
            )
        if not statements:
            raise ConsentError(f"Section {s_index} has no statements.")
        sections.append(
            {
                "heading": _text(
                    section.get("heading"), where=f"Section {s_index}'s heading", required=False
                ),
                "text": _text(
                    section.get("text"), where=f"Section {s_index}'s text", required=False
                ),
                "note": _text(
                    section.get("note"), where=f"Section {s_index}'s note", required=False
                ),
                "statements": statements,
            }
        )
    if not any(st["required"] for sec in sections for st in sec["statements"]):
        raise ConsentError("A consent form needs at least one statement that is required.")
    return {
        "audience": audience,
        "version": version,
        "date": form_date.isoformat(),
        "title": _text(raw.get("title"), where='"title"', required=True, limit=400),
        "introduction": _text(raw.get("introduction"), where='"introduction"', required=False),
        "sections": sections,
        "researcher_statement": _text(
            raw.get("researcher_statement"), where='"researcher_statement"', required=False
        ),
        "contact": _text(raw.get("contact"), where='"contact"', required=False),
    }


def canonical(spec: dict) -> str:
    """The form as stored and hashed: one canonical JSON text."""
    return json.dumps(spec, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def statements(spec: dict) -> list[dict]:
    return [st for section in spec["sections"] for st in section["statements"]]


_FORM_COLUMNS = (
    "id, study_id, audience, version, form_date, sha256, content, uploaded_by, uploaded_at_utc"
)


def _form_row(row, *, with_spec: bool = False) -> dict:
    spec = json.loads(row[6])
    out = {
        "id": row[0],
        "study_id": row[1],
        "audience": row[2],
        "version": row[3],
        "date": row[4].isoformat() if row[4] else None,
        "sha256": row[5],
        "statement_count": len(statements(spec)),
        "required_count": sum(1 for st in statements(spec) if st["required"]),
        "uploaded_by": row[7],
        "uploaded_at_utc": row[8],
    }
    if with_spec:
        out["spec"] = spec
    return out


def current_form(
    con, study_id: str | None, *, with_spec: bool = False, audience: str = AUDIENCE
) -> dict | None:
    """The study's consent form for an audience (the participants' unless
    said otherwise): its newest upload, or None."""
    if not study_id:
        return None
    row = con.execute(
        f"SELECT {_FORM_COLUMNS} FROM consent_forms WHERE study_id = ? AND audience = ? "
        "ORDER BY id DESC LIMIT 1",
        [study_id, audience],
    ).fetchone()
    return _form_row(row, with_spec=with_spec) if row else None


def find_form(con, form_id: int | None, *, with_spec: bool = False) -> dict | None:
    if form_id is None:
        return None
    row = con.execute(
        f"SELECT {_FORM_COLUMNS} FROM consent_forms WHERE id = ?", [form_id]
    ).fetchone()
    return _form_row(row, with_spec=with_spec) if row else None


def list_forms(
    con, study_id: str, *, with_spec: bool = False, audience: str | None = None
) -> list[dict]:
    """Every form a study has had, oldest first — one audience's, or all
    of them (each row says whose it is)."""
    rows = con.execute(
        f"SELECT {_FORM_COLUMNS} FROM consent_forms WHERE study_id = ? ORDER BY id", [study_id]
    ).fetchall()
    forms = [_form_row(r, with_spec=with_spec) for r in rows]
    return [f for f in forms if audience is None or f["audience"] == audience]


def required(con, study_id: str | None) -> bool:
    """Whether a study's sessions are gated on consent: it has a form."""
    return current_form(con, study_id) is not None


def upload_form(con, *, study_id: str, content, actor_id: int) -> dict:
    """Store a consent form for a study. The upload and its audit-log row
    are one transaction: no row, no form."""
    if pdb.find_study_config(con, study_id) is None:
        raise LookupError("Study not found")
    spec = parse_form(content)
    text = canonical(spec)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    audience = spec["audience"]
    whose = "judges' consent form" if audience == AUDIENCE_JUDGE else "consent form"
    before = current_form(con, study_id, audience=audience)
    if before is not None and before["sha256"] == digest:
        raise ConsentConflict("unchanged", f"That is the {whose} this study already has.")
    at = now_utc()
    con.execute("BEGIN")
    try:
        form_id = con.execute("SELECT nextval('consent_forms_seq')").fetchone()[0]
        con.execute(
            "INSERT INTO consent_forms (id, study_id, audience, version, form_date, sha256, "
            "content, uploaded_by, uploaded_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                form_id,
                study_id,
                audience,
                spec["version"],
                spec["date"],
                digest,
                text,
                actor_id,
                at,
            ],
        )
        audit_log.record(
            con,
            action=audit_log.UPLOAD,
            actor_id=actor_id,
            subject=f"{whose} for {study_id}",
            study_id=study_id,
            detail={
                "kind": "consent_form",
                "audience": audience,
                "consent_form_id": form_id,
                "version": spec["version"],
                "date": spec["date"],
                "statements": len(statements(spec)),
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
        "Consent form uploaded: study=%s audience=%s id=%d version=%s date=%s statements=%d "
        "sha256=%s by actor=%d%s",
        study_id,
        audience,
        form_id,
        spec["version"],
        spec["date"],
        len(statements(spec)),
        digest,
        actor_id,
        "" if before is None else f" — REPLACES version {before['version']}",
    )
    return find_form(con, form_id)


# ─── Records ─────────────────────────────────────────────────────────

_RECORD_COLUMNS = (
    "id, study_id, participant_id, token, status, reason, requested_by, requested_at_utc, "
    "form_id, form_version, form_sha256, answers, typed_name, given_at_utc, researcher_by, "
    "researcher_name, researcher_at_utc"
)
_RECORD_KEYS = [c.strip() for c in _RECORD_COLUMNS.split(",")]


def _record(row) -> dict:
    out = dict(zip(_RECORD_KEYS, row, strict=True))
    try:
        out["answers"] = json.loads(out["answers"]) if out["answers"] else {}
    except ValueError:
        out["answers"] = {}
    return out


def history(con, participant_id: int) -> list[dict]:
    """Every time a participant was asked, oldest first — as stored."""
    rows = con.execute(
        f"SELECT {_RECORD_COLUMNS} FROM consent_records WHERE participant_id = ? ORDER BY id",
        [participant_id],
    ).fetchall()
    return [_record(r) for r in rows]


def standing(con, participant_id: int) -> dict | None:
    """The participant's standing consent: the newest time they were
    asked, whether or not they have answered."""
    row = con.execute(
        f"SELECT {_RECORD_COLUMNS} FROM consent_records WHERE participant_id = ? "
        "ORDER BY id DESC LIMIT 1",
        [participant_id],
    ).fetchone()
    return _record(row) if row else None


def find_by_token(con, token: str) -> dict | None:
    if not token:
        return None
    row = con.execute(
        f"SELECT {_RECORD_COLUMNS} FROM consent_records WHERE token = ?", [token]
    ).fetchone()
    return _record(row) if row else None


def is_given(con, participant_id: int) -> bool:
    record = standing(con, participant_id)
    return record is not None and record["status"] == STATUS_GIVEN


def missing(con, study_id: str | None, participant_id: int | None) -> bool:
    """The gate: True when the study has a consent form and this
    participant's standing consent has not been given. False for a study
    without a form, and for a link with no participant behind it."""
    if participant_id is None or not required(con, study_id):
        return False
    return not is_given(con, participant_id)


def issue_link(con, *, participant: dict, actor_id: int | None, reason: str = "") -> dict:
    """Ask a participant for consent: create their personal link. Asked
    while a link is already waiting, it returns that link. Asked of
    someone who has consented, it is *asking again* — it needs a reason,
    and it sets their consent aside until they complete the form again."""
    study_id = participant["study_id"]
    if not required(con, study_id):
        raise ConsentConflict(
            "no_form", "This study has no consent form yet: upload one before asking anyone."
        )
    before = standing(con, participant["id"])
    if before is not None and before["status"] == STATUS_REQUESTED:
        return before
    why = " ".join((reason or "").split())
    if before is not None and len(why) < REASON_MIN_CHARS:
        raise ConsentError(
            "Asking again sets this participant's consent aside until they complete the form "
            "again: say why, in a sentence."
        )
    con.execute(
        "INSERT INTO consent_records (study_id, participant_id, token, status, reason, "
        "requested_by, requested_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            study_id,
            participant["id"],
            secrets.token_urlsafe(32),
            STATUS_REQUESTED,
            why[:1000],
            actor_id,
            now_utc(),
        ],
    )
    log = logger.info if before is None else logger.warning
    log(
        "Consent link issued: study=%s participant=%s by actor=%s%s",
        study_id,
        participant["participant_code"],
        actor_id,
        "" if before is None else f" — ASKED AGAIN, the earlier consent is set aside: {why!r}",
    )
    return standing(con, participant["id"])


def _numbers(items: list[dict]) -> str:
    numbers = [st["number"] for st in items]
    if len(numbers) == 1:
        return f"Statement {numbers[0]} is"
    if numbers == list(range(numbers[0], numbers[-1] + 1)):
        return f"Statements {numbers[0]} to {numbers[-1]} are"
    return "Statements " + ", ".join(str(n) for n in numbers[:-1]) + f" and {numbers[-1]} are"


def validate_answers(spec: dict, answers, typed_name) -> tuple[dict, str]:
    """What a participant submitted, checked against the form: a yes or
    no for every statement and nothing else, every required statement
    ticked, and a name."""
    all_statements = statements(spec)
    if not isinstance(answers, dict) or set(answers) != {st["key"] for st in all_statements}:
        raise ConsentError("The form on your screen is out of date: please reload the page.")
    if any(not isinstance(v, bool) for v in answers.values()):
        raise ConsentError("Each statement is either ticked or not.")
    needed = [st for st in all_statements if st["required"]]
    if not all(answers[st["key"]] for st in needed):
        raise ConsentError(
            f"{_numbers(needed)} required to take part. If you do not agree with one of "
            "them you cannot take part — please ask the study team anything you are unsure of."
        )
    name = " ".join(typed_name.split()) if isinstance(typed_name, str) else ""
    if not TYPED_NAME_MIN <= len(name) <= TYPED_NAME_MAX:
        raise ConsentError("Please type your full name: it stands for your signature.")
    return {st["key"]: answers[st["key"]] for st in all_statements}, name


def _open_record(con, token: str) -> dict:
    record = find_by_token(con, token)
    if record is None:
        raise LookupError("Consent link not found")
    return record


def give(con, *, token: str, answers, typed_name) -> dict:
    """Store a participant's completed consent form: the form they were
    shown (the study's current one), each answer, their typed name, now."""
    record = _open_record(con, token)
    newest = standing(con, record["participant_id"])
    if newest["id"] != record["id"]:
        raise ConsentConflict(
            "replaced",
            "This link has been replaced by a newer one. Please use the latest link the "
            "study team sent you.",
        )
    if record["status"] == STATUS_GIVEN:
        raise ConsentConflict("already_given", "This consent form has already been completed.")
    form = current_form(con, record["study_id"], with_spec=True)
    if form is None:
        raise ConsentConflict("no_form", "The consent form is not available at the moment.")
    stored, name = validate_answers(form["spec"], answers, typed_name)
    return _fill(con, record, form, stored, name)


def _fill(con, record: dict, form: dict, stored: dict, name: str) -> dict:
    """Turn a waiting record into a consent given: the form answered,
    the answers, the name, now."""
    at = now_utc()
    con.execute(
        "UPDATE consent_records SET status = ?, form_id = ?, form_version = ?, form_sha256 = ?, "
        "answers = ?, typed_name = ?, given_at_utc = ? WHERE id = ? AND status = ?",
        [
            STATUS_GIVEN,
            form["id"],
            form["version"],
            form["sha256"],
            json.dumps(stored, sort_keys=True),
            name,
            at,
            record["id"],
            STATUS_REQUESTED,
        ],
    )
    given = find_by_token(con, record["token"])
    participant = pdb.find_study_participant(con, record["participant_id"]) or {}
    # The journal says that consent was given and what was chosen — under
    # the code, never the name typed.
    logger.info(
        "Consent given: study=%s participant=%s form_version=%s record=%d choices=%s",
        record["study_id"],
        participant.get("participant_code"),
        form["version"],
        record["id"],
        choices(given, form["spec"]),
    )
    return given


def give_for_participant(con, *, participant: dict, answers, typed_name) -> dict:
    """Store a consent given on the participant's own page
    (participant_page.py). The page shows the form whenever consent is
    missing, so nobody has to have asked first: if no request is waiting,
    one is made here and filled in the same breath."""
    record = standing(con, participant["id"])
    if record is not None and record["status"] == STATUS_GIVEN:
        raise ConsentConflict("already_given", "This consent form has already been completed.")
    form = current_form(con, participant["study_id"], with_spec=True)
    if form is None:
        raise ConsentConflict("no_form", "The consent form is not available at the moment.")
    stored, name = validate_answers(form["spec"], answers, typed_name)
    if record is None:
        con.execute(
            "INSERT INTO consent_records (study_id, participant_id, token, status, reason, "
            "requested_by, requested_at_utc) VALUES (?, ?, ?, ?, '', NULL, ?)",
            [
                participant["study_id"],
                participant["id"],
                secrets.token_urlsafe(32),
                STATUS_REQUESTED,
                now_utc(),
            ],
        )
        record = standing(con, participant["id"])
    return _fill(con, record, form, stored, name)


def choices(record: dict | None, spec: dict | None) -> dict:
    """The answers to the statements the platform acts on, by `use`.
    A use the form does not have is absent; a consent not given is {}."""
    if record is None or record["status"] != STATUS_GIVEN or spec is None:
        return {}
    return {
        st["use"]: bool(record["answers"].get(st["key"]))
        for st in statements(spec)
        if st["use"] is not None
    }


def researcher_statement(con, *, participant: dict, actor: dict) -> dict:
    """Add the researcher's statement to a participant's standing consent,
    under the name of the member of staff making it."""
    record = standing(con, participant["id"])
    if record is None or record["status"] != STATUS_GIVEN:
        raise ConsentConflict(
            "not_given", "The participant has not completed the consent form yet."
        )
    if record["researcher_at_utc"] is not None:
        raise ConsentConflict(
            "already_made",
            f"The researcher's statement was made by {record['researcher_name']}.",
        )
    form = find_form(con, record["form_id"], with_spec=True)
    if form is None or not form["spec"]["researcher_statement"]:
        raise ConsentConflict("no_statement", "This consent form has no researcher's statement.")
    name = (actor.get("display_name") or actor.get("email") or "").strip()
    con.execute(
        "UPDATE consent_records SET researcher_by = ?, researcher_name = ?, researcher_at_utc = ? "
        "WHERE id = ? AND researcher_at_utc IS NULL",
        [actor["id"], name, now_utc(), record["id"]],
    )
    logger.info(
        "Researcher's statement made: study=%s participant=%s record=%d form_version=%s "
        "by actor=%d",
        participant["study_id"],
        participant["participant_code"],
        record["id"],
        record["form_version"],
        actor["id"],
    )
    return standing(con, participant["id"])


# ─── Views ───────────────────────────────────────────────────────────


def _public_form(spec: dict) -> dict:
    """The form as a participant is shown it."""
    return {
        k: spec[k] for k in ("version", "date", "title", "introduction", "sections", "contact")
    }


def public_view(con, token: str) -> dict:
    """What the consent page shows for a link: the form to complete, or —
    once completed — what was agreed, which is the participant's copy.
    Never anything about the participant that they did not type here."""
    record = _open_record(con, token)
    newest = standing(con, record["participant_id"])
    if newest["id"] != record["id"]:
        return {"state": "replaced"}
    return _view_of(con, record, record["study_id"])


def page_view(con, participant: dict) -> dict:
    """The consent part of a participant's own page: `not_required` in a
    study with no form; otherwise the form to complete whenever their
    consent is missing, and their copy once it is in."""
    record = standing(con, participant["id"])
    if record is None or record["status"] != STATUS_GIVEN:
        if not required(con, participant["study_id"]):
            return {"state": "not_required"}
        record = None
    return _view_of(con, record, participant["study_id"])


def _view_of(con, record: dict | None, study_id: str) -> dict:
    if record is not None and record["status"] == STATUS_GIVEN:
        form = find_form(con, record["form_id"], with_spec=True)
        return {
            "state": "given",
            "form": _public_form(form["spec"]),
            "answers": record["answers"],
            "typed_name": record["typed_name"],
            "given_at_utc": _iso(record["given_at_utc"]),
            "researcher": (
                {
                    "statement": form["spec"]["researcher_statement"],
                    "name": record["researcher_name"],
                    "at_utc": _iso(record["researcher_at_utc"]),
                }
                if record["researcher_at_utc"]
                else None
            ),
        }
    form = current_form(con, study_id, with_spec=True)
    if form is None:
        return {"state": "unavailable"}
    return {
        "state": "open",
        "form": _public_form(form["spec"]),
        "typed_name_min": TYPED_NAME_MIN,
        "typed_name_max": TYPED_NAME_MAX,
    }


def roster_view(con, participant: dict) -> dict:
    """What a roster row says about a participant's consent."""
    form = current_form(con, participant["study_id"])
    record = standing(con, participant["id"])
    if form is None and record is None:
        return {"required": False, "state": "not_required"}
    earlier = con.execute(
        "SELECT count(*) FROM consent_records WHERE participant_id = ? AND status = ? AND id < ?",
        [participant["id"], STATUS_GIVEN, record["id"] if record else 0],
    ).fetchone()[0]
    out = {
        "required": form is not None,
        "state": "none" if record is None else record["status"],
        "current_version": form["version"] if form else None,
        "earlier_consents": int(earlier),
    }
    if record is None:
        return out
    if record["status"] == STATUS_REQUESTED:
        return {
            **out,
            "token": record["token"],
            "requested_at_utc": _iso(record["requested_at_utc"]),
        }
    answered = find_form(con, record["form_id"], with_spec=True)
    return {
        **out,
        "form_version": record["form_version"],
        "outdated": bool(form and record["form_sha256"] != form["sha256"]),
        "given_at_utc": _iso(record["given_at_utc"]),
        "choices": choices(record, answered["spec"] if answered else None),
        "researcher": (
            {"name": record["researcher_name"], "at_utc": _iso(record["researcher_at_utc"])}
            if record["researcher_at_utc"]
            else None
        ),
        "researcher_statement_expected": bool(
            answered and answered["spec"]["researcher_statement"]
        ),
        # The statement's own words (the form's, nothing personal), so the
        # page can show them where the statement is made.
        "researcher_statement": answered["spec"]["researcher_statement"] if answered else "",
    }


def detail(con, participant: dict) -> dict:
    """A participant's completed form for the staff's screen — statement
    by statement, as answered — and how often they were asked."""
    record = standing(con, participant["id"])
    asked = history(con, participant["id"])
    out = {
        "participant_code": participant["participant_code"],
        "state": "none" if record is None else record["status"],
        "asked": [
            {
                "status": r["status"],
                "requested_at_utc": _iso(r["requested_at_utc"]),
                "given_at_utc": _iso(r["given_at_utc"]),
                "form_version": r["form_version"],
                "reason": r["reason"],
            }
            for r in asked
        ],
    }
    if record is None or record["status"] != STATUS_GIVEN:
        return out
    form = find_form(con, record["form_id"], with_spec=True)
    spec = form["spec"]
    return {
        **out,
        "form": {"version": spec["version"], "date": spec["date"], "title": spec["title"]},
        "statements": [
            {
                "number": st["number"],
                "text": st["text"],
                "required": st["required"],
                "use": st["use"],
                "agreed": bool(record["answers"].get(st["key"])),
            }
            for st in statements(spec)
        ],
        "typed_name": record["typed_name"],
        "given_at_utc": _iso(record["given_at_utc"]),
        "researcher_statement": spec["researcher_statement"],
        "researcher": (
            {"name": record["researcher_name"], "at_utc": _iso(record["researcher_at_utc"])}
            if record["researcher_at_utc"]
            else None
        ),
    }


def release_choices(con, participant: dict) -> dict:
    """What the study export carries about a participant's consent, under
    their code: that it was given, when and under which version, and the
    choices that govern release. Never the name, never the link."""
    record = standing(con, participant["id"])
    if record is None or record["status"] != STATUS_GIVEN:
        return {"given": False}
    form = find_form(con, record["form_id"], with_spec=True)
    chosen = choices(record, form["spec"] if form else None)
    return {
        "given": True,
        "form_version": record["form_version"],
        "given_at_utc": record["given_at_utc"],
        "researcher_statement_made": record["researcher_at_utc"] is not None,
        **{use: chosen[use] for use in RELEASE_USES if use in chosen},
    }


def summary(con, study_id: str) -> dict:
    """The Study tab's consent line: the form, and how many of the
    study's participants have given consent."""
    form = current_form(con, study_id)
    names = {
        r[0]: r[1] or "" for r in con.execute("SELECT id, display_name FROM actors").fetchall()
    }
    participants = pdb.list_study_participants(con, study_id)
    given = sum(1 for p in participants if is_given(con, p["id"]))
    return {
        "study_id": study_id,
        "form": (
            {
                "version": form["version"],
                "date": form["date"],
                "sha256": form["sha256"],
                "statements": form["statement_count"],
                "required": form["required_count"],
                "uploaded_by": names.get(form["uploaded_by"], ""),
                "uploaded_at_utc": _iso(form["uploaded_at_utc"]),
                "earlier_forms": len(list_forms(con, study_id, audience=AUDIENCE)) - 1,
            }
            if form
            else None
        ),
        "participants": len(participants),
        "given": given,
        "uses": list(USES),
        "reason_min_chars": REASON_MIN_CHARS,
    }
