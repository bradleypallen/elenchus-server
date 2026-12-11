"""
judge_consent.py — the consent form an expert judge completes before rating.

Judges have their own information letter and consent form. The form is a
study's own, uploaded like the participants' (consent.py — its file says
`"audience": "judge"`), and **the judge completes it in the application**,
signed in, before the first pair opens. Nobody sends a link and nobody
checks a ticked box: the queue itself asks.

- **No consent, no rating.** In a study with a judges' form, a judge's
  pairs in that study are not in their queue, and cannot be opened, rated,
  ranked or guessed at, until the judge has completed the form
  (`missing`). A study with no judges' form is not gated.
- **One row per consent given** (`judge_consent_records`, platform
  migration `0034`): the form answered — id, version, SHA-256 — each
  statement's answer, the typed name that stands for a signature, and the
  time. The standing consent is the judge's newest row for the study, if
  it has not been set aside.
- **Asking again** (the form changed, or the judge wants to change an
  answer) marks the standing row set aside — who, when, why; the row's one
  update — so the queue asks again; the next consent is a new row. A new
  version of the form does not by itself touch consents already given.
  Nothing is ever deleted.
- **The typed name is in no export and no journal line.** The export
  carries, under the judge's pseudonym, that consent was given, under
  which version, and when. The choice to be thanked by name
  (`named_acknowledgement`) stays on the server, for the study team.

The module reads and writes the platform database only; callers hold the
platform lock for `give` and `set_aside`. Timestamps are explicit naive
UTC.
"""

from __future__ import annotations

import json
import logging

from . import consent
from .consent import ConsentConflict, ConsentError, now_utc

logger = logging.getLogger(__name__)

AUDIENCE = consent.AUDIENCE_JUDGE

_COLUMNS = (
    "id, study_id, judge_actor_id, form_id, form_version, form_sha256, answers, typed_name, "
    "given_at_utc, set_aside_by, set_aside_at_utc, set_aside_reason"
)
_KEYS = [c.strip() for c in _COLUMNS.split(",")]


def _record(row) -> dict:
    out = dict(zip(_KEYS, row, strict=True))
    out["answers"] = json.loads(out["answers"])
    return out


def current_form(con, study_id: str | None, *, with_spec: bool = False) -> dict | None:
    """The study's judges' consent form, or None."""
    return consent.current_form(con, study_id, with_spec=with_spec, audience=AUDIENCE)


def required(con, study_id: str | None) -> bool:
    """Whether judging in a study is gated on consent: it has a judges' form."""
    return current_form(con, study_id) is not None


def history(con, study_id: str, judge_actor_id: int) -> list[dict]:
    """Every consent a judge has given in a study, oldest first."""
    rows = con.execute(
        f"SELECT {_COLUMNS} FROM judge_consent_records "
        "WHERE study_id = ? AND judge_actor_id = ? ORDER BY id",
        [study_id, judge_actor_id],
    ).fetchall()
    return [_record(r) for r in rows]


def standing(con, study_id: str, judge_actor_id: int) -> dict | None:
    """The judge's consent in force for a study: their newest, unless it
    has been set aside."""
    rows = history(con, study_id, judge_actor_id)
    if not rows or rows[-1]["set_aside_at_utc"] is not None:
        return None
    return rows[-1]


def missing(con, study_id: str | None, judge_actor_id: int) -> bool:
    """The gate: the study has a judges' form and this judge's consent is
    not in."""
    if not study_id or not required(con, study_id):
        return False
    return standing(con, study_id, judge_actor_id) is None


def _studies_of(con, judge_actor_id: int) -> list[str]:
    """The studies a judge has pairs in, in the order they were first assigned."""
    rows = con.execute(
        "SELECT study_id, min(id) FROM text_pair_assignments WHERE judge_actor_id = ? "
        "GROUP BY study_id ORDER BY 2",
        [judge_actor_id],
    ).fetchall()
    return [r[0] for r in rows]


def _given_view(con, record: dict) -> dict:
    form = consent.find_form(con, record["form_id"], with_spec=True)
    return {
        "state": "given",
        "form_id": record["form_id"],
        "form": consent._public_form(form["spec"]),
        "answers": record["answers"],
        "typed_name": record["typed_name"],
        "given_at_utc": consent._iso(record["given_at_utc"]),
        "researcher": None,
    }


def overview(con, judge_actor_id: int, *, skip_studies=()) -> dict:
    """What a judge's own screen needs: the forms still to complete
    (`outstanding`, one per study they have work in), and their copies of
    the ones completed. A form is identified by its id — the judge's view
    carries nothing else about a study. `skip_studies` are studies there
    is nothing to ask about (the judge has withdrawn from them)."""
    outstanding, given = [], []
    for study_id in _studies_of(con, judge_actor_id):
        record = standing(con, study_id, judge_actor_id)
        if record is None and study_id in skip_studies:
            continue
        if record is not None:
            given.append(_given_view(con, record))
            continue
        form = current_form(con, study_id, with_spec=True)
        if form is None:
            continue
        outstanding.append(
            {
                "state": "open",
                "form_id": form["id"],
                "form": consent._public_form(form["spec"]),
                "typed_name_min": consent.TYPED_NAME_MIN,
                "typed_name_max": consent.TYPED_NAME_MAX,
            }
        )
    return {"outstanding": outstanding, "given": given}


def give(con, *, judge: dict, form_id: int, answers, typed_name) -> dict:
    """Store a judge's completed form. The form must be the judges' form
    now in force for a study the judge has work in, and not one they have
    already completed."""
    form = consent.find_form(con, form_id, with_spec=True)
    if (
        form is None
        or form["audience"] != AUDIENCE
        or form["study_id"] not in _studies_of(con, judge["id"])
    ):
        raise LookupError("Consent form not found")
    study_id = form["study_id"]
    current = current_form(con, study_id)
    if current["id"] != form["id"]:
        raise ConsentConflict(
            "replaced", "This form has been replaced by a newer one: please reload the page."
        )
    if standing(con, study_id, judge["id"]) is not None:
        raise ConsentConflict("already_given", "This consent form has already been completed.")
    stored, name = consent.validate_answers(form["spec"], answers, typed_name)
    record_id = con.execute("SELECT nextval('judge_consent_records_seq')").fetchone()[0]
    con.execute(
        "INSERT INTO judge_consent_records (id, study_id, judge_actor_id, form_id, form_version, "
        "form_sha256, answers, typed_name, given_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            record_id,
            study_id,
            judge["id"],
            form["id"],
            form["version"],
            form["sha256"],
            json.dumps(stored, sort_keys=True),
            name,
            now_utc(),
        ],
    )
    record = standing(con, study_id, judge["id"])
    logger.info(
        "Judge consent given: study=%s judge=%d record=%d form_version=%s choices=%s",
        study_id,
        judge["id"],
        record_id,
        form["version"],
        choices(record, form["spec"]),
    )
    return record


def choices(record: dict | None, spec: dict | None) -> dict:
    """The answers to the statements the platform can act on, by `use`."""
    if record is None or spec is None:
        return {}
    return {
        st["use"]: bool(record["answers"].get(st["key"]))
        for st in consent.statements(spec)
        if st["use"]
    }


def set_aside(con, *, study_id: str, judge_actor_id: int, actor_id: int, reason: str) -> None:
    """Ask a judge again: their standing consent is set aside (and kept),
    so their queue in this study shuts until the form is completed again."""
    record = standing(con, study_id, judge_actor_id)
    if record is None:
        raise ConsentConflict("nothing_to_set_aside", "This judge has no consent in force here.")
    why = " ".join((reason or "").split())
    if len(why) < consent.REASON_MIN_CHARS:
        raise ConsentError(
            "Asking again sets this judge's consent aside until they complete the form again: "
            "say why, in a sentence."
        )
    con.execute(
        "UPDATE judge_consent_records SET set_aside_by = ?, set_aside_at_utc = ?, "
        "set_aside_reason = ? WHERE id = ? AND set_aside_at_utc IS NULL",
        [actor_id, now_utc(), why[:1000], record["id"]],
    )
    logger.warning(
        "Judge consent set aside — ASKED AGAIN: study=%s judge=%d record=%d by actor=%d: %r",
        study_id,
        judge_actor_id,
        record["id"],
        actor_id,
        why,
    )


def panel_view(con, study_id: str, judge_actor_id: int) -> dict:
    """What the Judging tab says about a judge's consent in a study."""
    form = current_form(con, study_id, with_spec=True)
    rows = history(con, study_id, judge_actor_id)
    record = standing(con, study_id, judge_actor_id)
    if record is None:
        if form is None:
            return {"required": False, "state": "not_required"}
        return {
            "required": True,
            "state": "missing",
            "asked_again": bool(rows),
            "current_version": form["version"],
        }
    answered = consent.find_form(con, record["form_id"], with_spec=True)
    return {
        "required": form is not None,
        "state": "given",
        "form_version": record["form_version"],
        "given_at_utc": consent._iso(record["given_at_utc"]),
        "outdated": form is not None and form["sha256"] != record["form_sha256"],
        "current_version": form["version"] if form else None,
        "choices": choices(record, answered["spec"] if answered else None),
        "earlier_consents": len(rows) - 1,
    }


def detail(con, study_id: str, judge_actor_id: int) -> dict:
    """A judge's completed form, statement by statement, for the study's
    staff — with every earlier time they consented."""
    names = {
        r[0]: r[1] or "" for r in con.execute("SELECT id, display_name FROM actors").fetchall()
    }
    record = standing(con, study_id, judge_actor_id)
    out = {
        "judge_actor_id": judge_actor_id,
        "judge_name": names.get(judge_actor_id, ""),
        **panel_view(con, study_id, judge_actor_id),
        "history": [
            {
                "form_version": r["form_version"],
                "given_at_utc": consent._iso(r["given_at_utc"]),
                "set_aside_at_utc": consent._iso(r["set_aside_at_utc"]),
                "set_aside_by": names.get(r["set_aside_by"], "") if r["set_aside_by"] else None,
                "set_aside_reason": r["set_aside_reason"],
            }
            for r in history(con, study_id, judge_actor_id)
        ],
    }
    if record is None:
        return out
    form = consent.find_form(con, record["form_id"], with_spec=True)
    out.update(
        {
            "title": form["spec"]["title"],
            "form_date": form["date"],
            "form_sha256": record["form_sha256"],
            "typed_name": record["typed_name"],
            "statements": [
                {
                    "number": st["number"],
                    "text": st["text"],
                    "required": st["required"],
                    "use": st["use"],
                    "agreed": bool(record["answers"].get(st["key"])),
                }
                for st in consent.statements(form["spec"])
            ],
        }
    )
    return out


def export_view(con, study_id: str, judge_actor_id: int) -> dict:
    """What the study export says of a judge's consent: that it was given,
    under which version of the form, and when. Not the name, not the
    choice about being thanked by name."""
    record = standing(con, study_id, judge_actor_id)
    if record is None:
        return {"given": False}
    return {
        "given": True,
        "form_version": record["form_version"],
        "given_at_utc": consent._iso(record["given_at_utc"]),
    }


def summary(con, study_id: str) -> dict | None:
    """The Study tab's line about the judges' form, or None if the study
    has none."""
    form = current_form(con, study_id)
    if form is None:
        return None
    names = {
        r[0]: r[1] or "" for r in con.execute("SELECT id, display_name FROM actors").fetchall()
    }
    judges = [
        r[0]
        for r in con.execute(
            "SELECT DISTINCT judge_actor_id FROM text_pair_assignments WHERE study_id = ?",
            [study_id],
        ).fetchall()
    ]
    return {
        "version": form["version"],
        "date": form["date"],
        "sha256": form["sha256"],
        "statements": form["statement_count"],
        "required": form["required_count"],
        "uploaded_by": names.get(form["uploaded_by"], ""),
        "uploaded_at_utc": consent._iso(form["uploaded_at_utc"]),
        "judges": len(judges),
        "given": sum(1 for j in judges if standing(con, study_id, j) is not None),
    }
