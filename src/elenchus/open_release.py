"""
open_release.py — the open dataset: what of a study may be published.

The information letter: "We plan to publish the study's data openly …
This may include your finished texts, the transcripts of your exchanges
with the language model, and the record of claims and tensions from the
structured session, all under a code. The judges' ratings of your texts
and your questionnaire answers are published under a code for every
participant, because the study's results cannot be checked without
them. Before anything of yours is released, we send you your own
material. You then have 14 days to ask us to remove passages or to
withhold any item entirely."

`build` writes one archive, `release-{study}-{UTC time}.tar.gz`, beside
the study's exports. It is a different thing from the study export
(study_export.py), which is the team's own analysis set and is never
published. What is in it:

- **For every participant, under their code**: `participants.json` — the
  code, the allocated sequence, whether they withdrew, **their screening
  answers and the date of each of their sessions** (the PI's decision,
  2026-12-11: they are covariates the analyses use) — never the name; the
  panel's ratings of their
  texts with justifications, checklist answers, rankings and guesses
  (`ratings.json`, judges as `J-…`), and their questionnaire answers
  (`questionnaires.json`).
- **Their own material — only for those who agreed to it, and only once
  their review is over** (`material/{code}/session-{n}/`: `text.txt`,
  `transcript.json`, and for the structured session `record.json` and
  `moves.json`, the move log): the participant ticked open
  publication on the consent form, has not withdrawn, and their 14 days
  have passed or they said they had finished
  (`material_review.releasable`). Their choices are applied by
  `material_review.apply`: a withheld item is absent, a removed passage
  is `material_review.REMOVED_MARK`, and an item whose passages do not
  match what was marked is left out whole and listed in the manifest.
- **`manifest.json`** says what the archive holds and what it does not:
  whose material is in it, whose review is still open (and until when —
  an archive built early is partial, and says so), how many did not
  agree or withdrew, how many items were withheld and passages removed.

Never in it: names, the names key, staff, the time of day of a session,
the capture logs, drafts, the session log, deviations, interview
transcripts, the consent records, or anything of a participant whose data
was erased beyond their code, their sequence and the panel's ratings —
their screening answers were erased with the rest, and the dates of their
sessions are left out with them.

**The archive is what participants allowed, not yet what is deposited.**
The data management plan publishes *de-identified* transcripts, through a
de-identification pipeline kept outside this application; this archive is
that pipeline's input, and the manifest says so (`deposit_ready: false`).

The archive and its audit-log row are one act: no row, no archive.
Nothing here writes to a session's database. Timestamps are UTC.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import tarfile
from datetime import UTC, datetime

from . import (
    __version__,
    audit_log,
    coverage_checklist,
    material_review,
    questionnaires,
    study_enrolment,
    text_judging,
    withdrawal,
)
from .db import platform as pdb
from .study_export import _build_pseudonyms

logger = logging.getLogger(__name__)

RELEASE_FORMAT_VERSION = "4"
PREFIX = "release"


def _write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, default=str)


def _code_of_text(con, text: dict) -> tuple[str | None, int | None]:
    session = pdb.find_study_session(con, text["session_id"]) or {}
    token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
    participant = (
        pdb.find_study_participant(con, token["participant_id"])
        if token.get("participant_id") is not None
        else None
    )
    return (participant["participant_code"] if participant else None), token.get("period")


def ratings(con, study_id: str, pseudonyms: dict) -> dict:
    """The panel's work, for every participant, under codes: per text the
    judges' latest ratings, justifications and checklist answers; per
    pair the latest ranking; per text the latest guess."""
    judge = lambda actor_id: pseudonyms.get(actor_id, f"J-{actor_id}")  # noqa: E731
    assignments = pdb.list_text_assignments_for_study(con, study_id)
    checklist = coverage_checklist.current(con, study_id, with_spec=True)
    texts, text_ref = [], {}
    for text in pdb.list_study_texts(con, study_id=study_id):
        code, period = _code_of_text(con, text)
        if code is None:
            continue  # a hand-issued test link: not a participant's text
        text_ref[text["id"]] = {"participant_code": code, "period": period}
        judged = []
        for a in assignments:
            if a["text_id"] != text["id"]:
                continue
            latest = pdb.latest_text_rating(con, a["id"])
            if latest is None:
                continue
            guess = pdb.latest_condition_guess(con, a["judge_actor_id"], text["id"])
            judged.append(
                {
                    "judge": judge(a["judge_actor_id"]),
                    "rubric_version": latest.get("rubric_version"),
                    "ratings": latest["ratings"],
                    "justifications": latest["justifications"],
                    "checklist": coverage_checklist.answered(con, a["id"], checklist),
                    "condition_guess": (
                        {"guess": guess["guess"], "confidence": guess["confidence"]}
                        if guess
                        else None
                    ),
                }
            )
        texts.append(
            {
                "participant_code": code,
                "period": period,
                "condition": text["condition"],
                "topic": coverage_checklist.topic_of(con, text),
                "topic_title": text["topic_title"],
                "word_count": text["word_count"],
                "judged_by": judged,
            }
        )
    rankings = []
    for pair in pdb.list_text_pairs_for_study(con, study_id):
        latest = pdb.latest_pair_ranking(con, pair["id"])
        preferred = text_ref.get(latest["preferred_text_id"]) if latest else None
        person = pdb.find_study_participant(con, pair["participant_id"])
        rankings.append(
            {
                "participant_code": person["participant_code"] if person else None,
                "judge": judge(pair["judge_actor_id"]),
                "preferred_period": preferred["period"] if preferred else None,
            }
        )
    return {
        "rubric": text_judging.rubric(),
        "coverage_checklist": (
            {"version": checklist["version"], "sha256": checklist["sha256"], **checklist["spec"]}
            if checklist
            else None
        ),
        "texts": texts,
        "rankings": rankings,
    }


def questionnaire_answers(con, study_id: str) -> list[dict]:
    """Every participant's questionnaire answers, under their code."""
    out = []
    for participant in pdb.list_study_participants(con, study_id):
        for period in (1, 2):
            token = pdb.find_participant_period_token(con, participant["id"], period)
            if not token or not token.get("session_id"):
                continue
            session = pdb.find_study_session(con, token["session_id"]) or {}
            for response in pdb.list_survey_responses_for_session(con, token["session_id"]):
                out.append(
                    {
                        "participant_code": participant["participant_code"],
                        "period": period,
                        "condition": session.get("condition"),
                        "instrument": response["instrument"],
                        "instrument_version": response["instrument_version"],
                        "responses": response["responses"],
                    }
                )
    return out


def _write_material(dest: str, items: list[dict]) -> None:
    """One participant's released items, as files."""
    for item in items:
        folder = os.path.join(dest, f"session-{item['period']}")
        os.makedirs(folder, exist_ok=True)
        if item["kind"] == material_review.KIND_TEXT:
            with open(os.path.join(folder, "text.txt"), "w", encoding="utf-8") as f:
                f.write("".join(u["text"] for u in item["units"]))
        elif item["kind"] == material_review.KIND_TRANSCRIPT:
            turns: list[dict] = []
            for unit in item["units"]:
                number, speaker = unit["group"].split(". ", 1)
                if not turns or turns[-1]["turn"] != int(number):
                    turns.append(
                        {
                            "turn": int(number),
                            "speaker": "participant" if speaker == "You" else "model",
                            "text": "",
                        }
                    )
                turns[-1]["text"] += unit["text"]
            _write_json(os.path.join(folder, "transcript.json"), turns)
        elif item["kind"] == material_review.KIND_MOVES:
            _write_json(
                os.path.join(folder, "moves.json"),
                [{"move": n, "text": unit["text"]} for n, unit in enumerate(item["units"], 1)],
            )
        else:
            record: dict[str, list[str]] = {}
            for unit in item["units"]:
                record.setdefault(unit["group"], []).append(unit["text"])
            _write_json(os.path.join(folder, "record.json"), record)


def participant_row(con, participant: dict, *, material_released: bool) -> dict:
    """One participant in the release's `participants.json`: the code,
    the allocation, whether they withdrew, their screening answers and
    the date of each session. Someone whose data was erased keeps only
    the code, the allocation and the fact."""
    gone = withdrawal.participant_state(con, participant["id"])
    erased = bool(gone and gone["data"] == withdrawal.DATA_ERASED)
    first = participant["first_topic"]
    sessions = []
    for period in (1, 2):
        token = pdb.find_participant_period_token(con, participant["id"], period)
        session = (
            pdb.find_study_session(con, token["session_id"])
            if token and token.get("session_id")
            else None
        )
        if session is None or erased:
            continue
        opened = session.get("opened_at")
        sessions.append(
            {
                "period": period,
                "condition": session.get("condition"),
                "topic": first if period == 1 else ("B" if first == "A" else "A"),
                # The day, not the time of day.
                "date": opened.date().isoformat() if opened is not None else None,
                "completed": session.get("state") == "complete",
            }
        )
    return {
        "participant_code": participant["participant_code"],
        "first_condition": participant["first_condition"],
        "first_topic": participant["first_topic"],
        "sequence": study_enrolment.sequence_letter(
            study_enrolment.Cell(participant["first_condition"], participant["first_topic"])
        ),
        "allocation": participant["allocation"],
        "withdrew": gone["data"] if gone else None,
        "material_released": material_released,
        "screening": (
            None
            if erased
            else {
                "ontology_experience": participant.get("ontology_experience") or None,
                "prior_llm_use": participant.get("prior_llm_use") or None,
                "nominated_topic": bool(participant.get("nominated_topic")),
            }
        ),
        "sessions": sessions,
    }


def preview(con, study_id: str) -> dict:
    """What a release built now would hold — counts and codes, read from
    the platform database alone."""
    released, in_review, did_not_agree, withdrew, not_finished = [], [], 0, 0, 0
    participants = pdb.list_study_participants(con, study_id)
    for participant in participants:
        state = material_review.state_of(con, participant)
        if state == material_review.STATE_WITHDRAWN:
            withdrew += 1
        elif state == material_review.STATE_NOT_CONSENTED:
            did_not_agree += 1
        elif material_review.releasable(con, participant):
            released.append(participant["participant_code"])
        elif state == material_review.STATE_OPEN:
            review = material_review.find(con, participant["id"])
            in_review.append(
                {
                    "participant_code": participant["participant_code"],
                    "until_utc": review["closes_at_utc"].isoformat() + "Z",
                }
            )
        else:
            not_finished += 1
    return {
        "participants": len(participants),
        "material_released": released,
        "material_in_review": in_review,
        "did_not_agree": did_not_agree,
        "withdrew": withdrew,
        "sessions_not_finished": not_finished,
    }


def build(study_id: str, *, output_dir: str, built_by: int | None, reg, load_base) -> dict:
    """Write the open release for a study and its audit-log row.
    `load_base(base_id)` reads a session's own database (read only)."""
    con = reg.platform_con()
    if pdb.find_study_config(con, study_id) is None:
        raise LookupError("Study not found")
    os.makedirs(output_dir, exist_ok=True)
    built_at = datetime.now(UTC).replace(tzinfo=None)
    name = f"{PREFIX}-{study_id}-{built_at.strftime('%Y%m%d-%H%M%S')}"
    staging = os.path.join(output_dir, f".staging-{name}")
    os.makedirs(staging)
    archive_path = os.path.join(output_dir, f"{name}.tar.gz")
    try:
        pseudonyms = _build_pseudonyms(con, study_id)
        participants = pdb.list_study_participants(con, study_id)
        counts = preview(con, study_id)
        withheld = removed = 0
        mismatched: list[str] = []
        for participant in participants:
            if participant["participant_code"] not in counts["material_released"]:
                continue
            items = material_review.build_items(con, participant, load_base=load_base)
            choices = material_review.latest_choices(con, participant["id"])
            released, bad = material_review.apply(items, choices)
            withheld += len(items) - len(released) - len(bad)
            removed += sum(i["passages_removed"] for i in released)
            mismatched += [f"{participant['participant_code']}:{key}" for key in bad]
            _write_material(
                os.path.join(staging, "material", participant["participant_code"]), released
            )
        if mismatched:
            logger.error(
                "Open release %s: %d item(s) left out because their passages no longer match "
                "what the participant marked: %s",
                study_id,
                len(mismatched),
                mismatched,
            )
        _write_json(
            os.path.join(staging, "participants.json"),
            [
                participant_row(
                    con,
                    p,
                    material_released=p["participant_code"] in counts["material_released"],
                )
                for p in participants
                if p.get("revealed_at") is not None
            ],
        )
        _write_json(os.path.join(staging, "ratings.json"), ratings(con, study_id, pseudonyms))
        _write_json(
            os.path.join(staging, "questionnaires.json"), questionnaire_answers(con, study_id)
        )
        manifest = {
            "study_id": study_id,
            "built_at_utc": built_at.isoformat() + "Z",
            "versions": {
                "elenchus": __version__,
                "release_format": RELEASE_FORMAT_VERSION,
                "rubric": text_judging.RUBRIC_VERSION,
                "questionnaires": questionnaires.INSTRUMENT_VERSION,
            },
            **counts,
            "complete": not counts["material_in_review"] and not counts["sessions_not_finished"],
            # The plan publishes de-identified transcripts: this archive is the
            # input to that step, which happens outside the application.
            "deposit_ready": False,
            "before_deposit": "De-identify the transcripts, and add the README and codebook, "
            "as the data management plan describes.",
            "items_withheld": withheld,
            "passages_removed": removed,
            "removed_mark": material_review.REMOVED_MARK,
            "items_left_out_for_mismatch": mismatched,
            "contents": {
                "participants.json": "Each participant's code and allocated sequence, whether "
                "they withdrew, their screening answers and the date of each of their sessions.",
                "ratings.json": "For every participant: the panel's ratings of each text, "
                "with justifications, coverage-checklist answers, rankings and guesses.",
                "questionnaires.json": "For every participant: their questionnaire answers. "
                f"`{questionnaires.COMPARATIVE}` (after session 2) compares the two sessions: "
                "each answer is the number of the session chosen, 0 for no difference.",
                "material/": "Texts, transcripts, records of claims and tensions and their move "
                "logs — only of "
                "participants who agreed to open publication and whose 14-day review is over, "
                "less what they withheld or removed.",
            },
        }
        _write_json(os.path.join(staging, "manifest.json"), manifest)
        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(staging, arcname=name)
        try:
            with reg.platform_lock:
                audit_log.record(
                    con,
                    action=audit_log.EXPORT_MADE,
                    actor_id=built_by,
                    subject=os.path.basename(archive_path),
                    study_id=study_id,
                    detail={
                        "kind": "open_release",
                        "material_released": len(counts["material_released"]),
                        "material_in_review": len(counts["material_in_review"]),
                        "items_withheld": withheld,
                        "passages_removed": removed,
                        **audit_log.file_facts(archive_path),
                    },
                )
        except Exception:
            with contextlib.suppress(OSError):
                os.remove(archive_path)
            logger.exception(
                "Open release %s removed: its audit row could not be written", study_id
            )
            raise
        logger.warning(
            "Open release built: study=%s file=%s material_of=%d in_review=%d withheld=%d "
            "passages_removed=%d by actor=%s",
            study_id,
            os.path.basename(archive_path),
            len(counts["material_released"]),
            len(counts["material_in_review"]),
            withheld,
            removed,
            built_by,
        )
        return {"archive": archive_path, "name": os.path.basename(archive_path), **manifest}
    finally:
        shutil.rmtree(staging, ignore_errors=True)
