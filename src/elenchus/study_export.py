"""
study_export.py — per-study, analysis-ready data export.

Walks everything one study produced and packages it as a tar.gz the
research team can archive (Zenodo, CC BY 4.0 per the proposal) and
analyze downstream. Layout inside the archive:

    study-{study_id}-{timestamp}/
      manifest.json                  — export metadata + content listing
      text_judging.json              — the panel's ratings of the submitted
                                       texts, UNBLINDED for analysis: each
                                       text's condition / participant /
                                       period beside every judge's ratings
                                       (full revision history, newest last)
      deviations.json                — protocol deviations, every session
      allocation.json                — the seed's hash, the list's hash, each
                                       participant's sequence (the seed itself
                                       is in the side file with the names)
      participants.json              — enrolled participants: code, cell
                                       (first condition × first topic),
                                       allocation method — no names
      sessions/{pseudonym}-{cond}/   — one directory per session
        deviations.json              — this session's protocol deviations
        session.json                 — lifecycle row (pseudonymized), with the
                                       session's topic
        text.json                    — the submitted text: the judged artifact
        text_snapshots.json          — every autosaved draft that led to it
        editor_events.json           — pastes (length + time only), soft
                                       timer warnings shown
        state.json                   — dialectic state (position, T, I, atoms)
        transcript.json              — conversation turns
        turn_log.json                — per-exchange capture: raw LLM output,
                                       parse path, state before/after, timing
        state_events.json            — every state transition, with its
                                       source (opponent / ui / direct) and turn
        surveys.json                 — questionnaire submissions
        integrity.json               — usage stats + content metrics
        base/                        — DuckDB EXPORT DATABASE dump
                                       (schema.sql + load.sql + data)

Pseudonymization. The archive uses opaque IDs (P-001, P-002 for
participants in actor-id order; J-001... for judges). The mapping
from real actor_id → pseudonym is written to a SEPARATE file next to
the archive (`{archive}.pseudonyms.json`), never inside it — that
file stays with ADSA's participant tracking and is excluded from any
public deposit. No emails or display names appear anywhere in the
archive; numeric actor ids inside the per-base DuckDB dumps are
unlinkable without platform.actors, which is not exported.

The per-base dump uses DuckDB `EXPORT DATABASE` (same mechanism as
backup.py) rather than copying the live .duckdb file — the export is
a consistent MVCC snapshot even if a session were somehow still
writing.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import logging
import os
import shutil
import tarfile

from . import (
    audit_log,
    consent,
    coverage_checklist,
    designated_model,
    drift_probe,
    duckdb_dump,
    judge_consent,
    questionnaires,
    session_clock,
    session_log,
    study_enrolment,
    study_log,
    study_text,
    text_judging,
    turn_log,
    withdrawal,
)
from .db import get_registry
from .db import platform as pdb
from .integrity import compute_base_integrity

logger = logging.getLogger(__name__)

# "2": sessions carry the participant code, period and allocation
# (crossover linkage), the submitted text and its draft history, and the
# capture log; `participants.json` added; session tokens no longer exported.
# "4": the legacy paired-report flow is gone — no `judging.json`, no
# per-session `reports.json`, no `judge_packages` in the manifest.
# "5": each session carries `clock.json` (pauses and time given back; time
# on the task is net of both) and `session_log.json` (the administrator's
# log); deviations carry `minutes`; the manifest's `versions` name the
# questionnaire version and the order the battery was given in.
# "6": `model.json` (the study's designated model, every designation and
# every model check) and `probes.json` (each probe set as uploaded and each
# run with what every commitment set returned).
# "7": each participant in `participants.json` carries `consent` — given or
# not, under which form version and when, and the choices that govern
# release; `consent_forms.json` has the forms as uploaded. The consent
# records themselves (the typed name, the link) are in no export.
# "12": after session 2, `surveys.json` may hold the comparative questions
# (instrument `eeq_c`); the manifest's `versions.questionnaires` says what
# their answers mean.
EXPORT_FORMAT_VERSION = "12"


def _versions(con) -> dict:
    """What produced this archive — the "frozen as" table of the study's
    registration, checkable from the archive alone."""
    import importlib.metadata

    import duckdb

    from . import __version__ as elenchus_version
    from . import answer_format, prompts
    from .migrations.runner import current_schema_version
    from .text_judging import RUBRIC_VERSION

    try:
        pynmms = importlib.metadata.version("pynmms")
    except importlib.metadata.PackageNotFoundError:
        pynmms = "unknown"
    provider_libraries = {}
    for name in ("anthropic", "openai"):
        try:
            provider_libraries[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            provider_libraries[name] = "unknown"
    return {
        "elenchus": elenchus_version,
        "pynmms": pynmms,
        "duckdb": duckdb.__version__,
        # As installed when the archive was made. The Anthropic library
        # decides the API version each request carries (2.x: 2026-10-21).
        "provider_libraries": provider_libraries,
        "platform_schema": current_schema_version(con),
        "rubric": RUBRIC_VERSION,
        "export_format": EXPORT_FORMAT_VERSION,
        # Each response carries its own `instrument_version`; this is the
        # battery as it stands, and the order it is given in.
        "questionnaires": {
            "version": questionnaires.INSTRUMENT_VERSION,
            "order": list(questionnaires.ORDER),
            "after_session_2": {
                "instrument": questionnaires.COMPARATIVE,
                "answers": questionnaires.COMPARATIVE_ANSWERS,
            },
        },
        "session_log_form": session_log.FORM_VERSION,
        # The prompts in force when the export was taken: label + hash per
        # family. Each turn carries its own; this is the "frozen as" line.
        "prompts": prompts.versions(),
        # The shape the opponent's answers were held to (structured
        # outputs, answer_format.py); each turn records the label it was
        # constrained by (`turn_log.output_schema`).
        "answer_format": answer_format.identity(),
    }


def _json_default(obj):
    """Serialize datetimes and anything else json doesn't know."""
    return str(obj)


def _write_json(path: str, data) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=_json_default, ensure_ascii=False)


def _build_pseudonyms(con, study_id: str) -> dict[int, str]:
    """Deterministic opaque IDs: participants P-001... in actor-id
    order, judges J-001... in actor-id order. Researchers/admins who
    appear as issued_by/created_by are mapped to R-001... so no real
    id leaks through metadata either."""
    pseudonyms: dict[int, str] = {}

    participant_ids = sorted(
        {t["actor_id"] for t in pdb.list_participant_tokens(con, study_id=study_id)}
    )
    for i, actor_id in enumerate(participant_ids, 1):
        pseudonyms[actor_id] = f"P-{i:03d}"

    judge_ids: set[int] = set()
    staff_ids: set[int] = set()
    for token in pdb.list_participant_tokens(con, study_id=study_id):
        staff_ids.add(token["issued_by"])
    for participant in pdb.list_study_participants(con, study_id):
        staff_ids.add(participant["enrolled_by"])
    config = pdb.find_study_config(con, study_id)
    if config is not None:
        staff_ids.add(config["created_by"])
    for assignment in pdb.list_text_assignments_for_study(con, study_id):
        judge_ids.add(assignment["judge_actor_id"])
        staff_ids.add(assignment["assigned_by"])
    # Whoever ran the sessions: the person who logged a deviation, paused
    # a clock or filled in a session log need not have enrolled anyone.
    for deviation in pdb.list_session_deviations(con, study_id=study_id):
        staff_ids.add(deviation["logged_by"])
    for session in pdb.list_sessions_for_study(con, study_id):
        for adjustment in session_clock.list_for_session(con, session["id"]):
            staff_ids.update((adjustment["started_by"], adjustment["ended_by"]))
        for entry in session_log.entries(con, session["id"]):
            staff_ids.add(entry["logged_by"])
    # ... and whoever looked after the model: designations, checks, the
    # probe set and its runs.
    for designation in designated_model.history(con, study_id):
        staff_ids.add(designation["set_by"])
    for check in designated_model.checks(con, study_id):
        staff_ids.add(check["checked_by"])
    for probe_set in drift_probe.list_sets(con, study_id):
        staff_ids.add(probe_set["uploaded_by"])
    for form in consent.list_forms(con, study_id):
        staff_ids.add(form["uploaded_by"])
    for checklist in coverage_checklist.list_all(con, study_id):
        staff_ids.add(checklist["uploaded_by"])
    for run in drift_probe.list_runs(con, study_id):
        staff_ids.add(run["started_by"])
    # Withdrawals: whoever recorded one, and a judge whose ratings were
    # erased (who has no assignment left to be found by).
    for entry in study_log.entries(con, study_id):
        staff_ids.add(entry["logged_by"])
    for row in withdrawal.list_for_study(con, study_id):
        staff_ids.add(row["recorded_by"])
        if row["judge_actor_id"] is not None:
            judge_ids.add(row["judge_actor_id"])
    staff_ids.discard(None)

    for i, actor_id in enumerate(sorted(judge_ids - set(pseudonyms)), 1):
        pseudonyms[actor_id] = f"J-{i:03d}"
    for i, actor_id in enumerate(sorted(staff_ids - set(pseudonyms)), 1):
        pseudonyms[actor_id] = f"R-{i:03d}"
    return pseudonyms


def _pseudonymize(value, pseudonyms: dict[int, str]):
    """Recursively replace any dict key ending in `actor_id` /
    `_by` (issuer/creator fields) with the pseudonym. Conservative:
    only known identity-bearing keys are touched, so report content
    and survey responses pass through untouched."""
    identity_keys = {
        "actor_id",
        "judge_actor_id",
        "issued_by",
        "assigned_by",
        "created_by",
        "owner_id",
        "participant_actor_id",
        "logged_by",  # session_deviations, session_log: the researcher, or None (platform)
        "started_by",  # clock.json: who paused the clock / gave time back; probes.json
        "ended_by",  # clock.json: who resumed it
        "checked_by",  # model.json: who asked the provider which model answers
        "uploaded_by",  # probes.json: who uploaded the probe set
        "set_by",  # allocation.json: who set the seed
        "revealed_by",  # who scheduled session 1
        "recorded_by",  # withdrawals.json: who recorded the withdrawal
    }
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in identity_keys and isinstance(v, int):
                out[k] = pseudonyms.get(v, f"UNMAPPED-{v}")
            else:
                out[k] = _pseudonymize(v, pseudonyms)
        return out
    if isinstance(value, list):
        return [_pseudonymize(v, pseudonyms) for v in value]
    return value


def export_study(
    study_id: str,
    *,
    output_dir: str | None = None,
    exported_by: int | None = None,
) -> dict:
    """Export everything `study_id` produced. Returns metadata:
    {archive, pseudonym_file, sessions_exported, sessions_failed}.

    Every export is a row in the audit log (`audit_log.py`), written
    here so that no caller can build an archive without one:
    `exported_by` is the account that asked for it, None for a run on
    the server itself. If the row cannot be written the archive and its
    names key are removed and the error is raised.

    Individual session failures (corrupt base file, missing data) are
    recorded in the manifest and the return value rather than
    aborting the run — a single broken session must not block the
    rest of the cohort's export.
    """
    reg = get_registry()
    con = reg.platform_con()

    if output_dir is None:
        # Default next to the platform DB: {data_dir}/exports/.
        output_dir = os.path.join(os.path.dirname(reg.platform_path), "exports")
    os.makedirs(output_dir, exist_ok=True)

    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    archive_name = f"study-{study_id}-{ts}"
    staging = os.path.join(output_dir, f".staging-{archive_name}")
    os.makedirs(staging)

    pseudonyms = _build_pseudonyms(con, study_id)
    # A participant whose data was erased has session rows left as
    # tombstones and nothing behind them: they are not sessions to export.
    erased_tokens = {
        t["token"]
        for t in pdb.list_participant_tokens(con, study_id=study_id)
        if withdrawal.is_erased(con, t.get("participant_id"))
    }
    sessions = [
        s
        for s in pdb.list_sessions_for_study(con, study_id)
        if s.get("study_token") not in erased_tokens
    ]

    exported: list[dict] = []
    failed: list[dict] = []
    try:
        sessions_dir = os.path.join(staging, "sessions")
        os.makedirs(sessions_dir, exist_ok=True)

        for session in sessions:
            pseudonym = pseudonyms.get(session["actor_id"], f"UNMAPPED-{session['actor_id']}")
            label = f"{pseudonym}-{session['condition'] or 'unknown'}"
            try:
                _export_one_session(
                    reg, con, session, pseudonyms, os.path.join(sessions_dir, label)
                )
                exported.append({"session_id": session["id"], "label": label})
            except Exception as e:
                logger.exception("Export failed for session %d", session["id"])
                failed.append({"session_id": session["id"], "label": label, "error": str(e)})

        manifest = {
            "study_id": study_id,
            # A development study is the team's own tuning material, not a
            # registered run (migration 0024); an analysis must not
            # mistake its export for one.
            "development": bool((pdb.find_study_config(con, study_id) or {}).get("development")),
            "export_format_version": EXPORT_FORMAT_VERSION,
            "versions": _versions(con),
            "exported_at": ts,
            # Columns named `*_at` in the platform tables (opened_at,
            # submitted_at, …) are naive timestamps in THIS zone — DuckDB
            # fills them in the server's local time. The capture log's
            # `at_utc` fields are UTC regardless.
            "server_timezone": con.execute("SELECT current_setting('TimeZone')").fetchone()[0],
            "sessions_exported": exported,
            "sessions_failed": failed,
            "pseudonymization": (
                "Actor identities are replaced by opaque IDs (P-*, J-*, R-*). "
                "The identity mapping is held separately by the research team "
                "and is NOT part of this archive."
            ),
        }
        _write_json(os.path.join(staging, "manifest.json"), manifest)

        # The panel's ratings of the submitted texts. Unblinded — this
        # is the analysis set: condition, participant and period sit
        # beside each judge's ratings. Every submission is included
        # (a judge may revise); the last in `ratings` is the one that
        # counts. `rubric` records the wording the panel rated against.
        text_assignments = pdb.list_text_assignments_for_study(con, study_id)
        text_judging_rows = []
        for text in pdb.list_study_texts(con, study_id=study_id):
            session = pdb.find_study_session(con, text["session_id"]) or {}
            token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
            person = (
                pdb.find_study_participant(con, token["participant_id"])
                if token.get("participant_id") is not None
                else None
            )
            text_judging_rows.append(
                {
                    "text_id": text["id"],
                    "session_id": text["session_id"],
                    "actor_id": text["actor_id"],
                    "participant_code": person["participant_code"] if person else None,
                    "period": token.get("period"),
                    "condition": text["condition"],
                    "topic_title": text["topic_title"],
                    "word_count": text["word_count"],
                    "active_elapsed_seconds": text["active_elapsed_seconds"],
                    "assignments": [
                        {
                            "assignment_id": a["id"],
                            "pair_id": a["pair_id"],
                            "judge_actor_id": a["judge_actor_id"],
                            "assigned_by": a["assigned_by"],
                            "assigned_at": a["assigned_at"],
                            "queue_position": a["position"],
                            "status": a["status"],
                            "completed_at": a["completed_at"],
                            "ratings": pdb.list_text_ratings(con, a["id"]),
                            # Every coverage checklist the judge submitted
                            # for this text; the last counts, if it answers
                            # the checklist in force.
                            "checklists": coverage_checklist.export_responses(con, a["id"]),
                        }
                        for a in text_assignments
                        if a["text_id"] == text["id"]
                    ],
                }
            )
        # The pairs (migration 0020): which text each judge saw as "A",
        # their rankings (every submission; the last counts), and their
        # condition guesses per text.
        pairs_out = []
        for pair in pdb.list_text_pairs_for_study(con, study_id):
            person = pdb.find_study_participant(con, pair["participant_id"])
            pairs_out.append(
                {
                    "pair_id": pair["id"],
                    "participant_code": person["participant_code"] if person else None,
                    "judge_actor_id": pair["judge_actor_id"],
                    "labels": {"A": pair["label_a_text_id"], "B": pair["label_b_text_id"]},
                    "assigned_by": pair["assigned_by"],
                    "assigned_at": pair["assigned_at"],
                    "queue_position": pair["position"],
                    "status": pair["status"],
                    "completed_at": pair["completed_at"],
                    "rankings": pdb.list_pair_rankings(con, pair["id"]),
                }
            )
        guesses_out = [
            g
            for text in text_judging_rows
            for g in pdb.list_condition_guesses(con, text_id=text["text_id"])
        ]
        _write_json(
            os.path.join(staging, "text_judging.json"),
            _pseudonymize(
                {
                    "rubric": text_judging.rubric(),
                    # The coverage checklist(s) the judges completed: every
                    # version the study has had, the last being in force.
                    "coverage_checklists": coverage_checklist.list_all(
                        con, study_id, with_spec=True
                    ),
                    "texts": text_judging_rows,
                    "pairs": pairs_out,
                    "condition_guesses": guesses_out,
                    # Each judge's consent: that it was given, under
                    # which version of the judges' form, and when.
                    "judges": [
                        {
                            "judge_actor_id": judge_id,
                            "consent": judge_consent.export_view(con, study_id, judge_id),
                        }
                        for judge_id in sorted({p["judge_actor_id"] for p in pairs_out})
                    ],
                },
                pseudonyms,
            ),
        )
        logger.info(
            "Exported text judging for %s: %d texts, %d assignments, %d completed",
            study_id,
            len(text_judging_rows),
            len(text_assignments),
            sum(1 for a in text_assignments if a["status"] == "completed"),
        )

        # The roster, minus anything identifying: the code is the
        # researcher-assigned sequence number, the name stays out.
        participants = pdb.list_study_participants(con, study_id)
        _write_json(
            os.path.join(staging, "participants.json"),
            [
                {
                    "participant_code": p["participant_code"],
                    "first_condition": p["first_condition"],
                    "first_topic": p["first_topic"],
                    "allocation": p["allocation"],
                    "sequence": study_enrolment.sequence_letter(
                        study_enrolment.Cell(p["first_condition"], p["first_topic"])
                    ),
                    "block_index": p["block_index"],
                    "revealed_at": p["revealed_at"],
                    # participants.json is written without `_pseudonymize`
                    # (its keys are mapped by hand, like `enrolled_by`).
                    "revealed_by": (
                        pseudonyms.get(p["revealed_by"], f"UNMAPPED-{p['revealed_by']}")
                        if p["revealed_by"] is not None
                        else None
                    ),
                    # Screening covariates (Registered Report §2.2).
                    "ontology_experience": p["ontology_experience"],
                    "prior_llm_use": p["prior_llm_use"],
                    "nominated_topic": p["nominated_topic"],
                    "enrolled_at": p["enrolled_at"],
                    "enrolled_by": pseudonyms.get(
                        p["enrolled_by"], f"UNMAPPED-{p['enrolled_by']}"
                    ),
                    # Consent, under the code: that it was given, when and
                    # under which version of the form, and the two choices
                    # that decide what of theirs may be released. The record
                    # itself — the name typed — stays on the server.
                    "consent": consent.release_choices(con, p),
                    # None, or that they withdrew: with their data kept,
                    # or erased (then nothing else of theirs is here).
                    "withdrawn": (
                        {
                            "data": gone["data"],
                            "asked_on": gone["asked_on"],
                            "recorded_at_utc": gone["recorded_at_utc"],
                        }
                        if (gone := withdrawal.participant_state(con, p["id"]))
                        else None
                    ),
                }
                for p in participants
            ],
        )
        # The flow of people through the study: every withdrawal, under
        # the code (a judge under their pseudonym), kept or erased.
        _write_json(
            os.path.join(staging, "withdrawals.json"),
            _pseudonymize(withdrawal.export_view(con, study_id), pseudonyms),
        )
        # The protocol log's own entries: deviations not tied to a session
        # and data requests. With deviations.json and withdrawals.json it
        # is the one log the data management plan describes.
        _write_json(
            os.path.join(staging, "protocol_log.json"),
            _pseudonymize(
                [
                    {k: v for k, v in e.items() if k != "logged_by_name"}
                    for e in study_log.entries(con, study_id)
                ],
                pseudonyms,
            ),
        )
        config = pdb.find_study_config(con, study_id)
        seed = (config or {}).get("allocation_seed") or ""
        public_config = {k: v for k, v in (config or {}).items() if k != "allocation_seed"}
        _write_json(
            os.path.join(staging, "study_config.json"), _pseudonymize(public_config, pseudonyms)
        )
        # The allocation record (Registered Report §2.1): the hashes that
        # were deposited, and each participant's sequence. The seed itself
        # goes in the side file with the names key, not in the archive.
        planned_n = int((config or {}).get("planned_n") or 48)
        _write_json(
            os.path.join(staging, "allocation.json"),
            _pseudonymize(
                {
                    "seeded": bool(seed),
                    "planned_n": planned_n,
                    "seed_sha256": study_enrolment.seed_hash(seed) if seed else None,
                    "list_sha256": (
                        study_enrolment.allocation_hash(
                            study_enrolment.allocation_list(seed, planned_n)
                        )
                        if seed
                        else None
                    ),
                    "set_by": (config or {}).get("allocation_seed_set_by"),
                    "set_at": (config or {}).get("allocation_seed_set_at"),
                    "sequences": [
                        {
                            "participant_code": p["participant_code"],
                            "sequence": study_enrolment.sequence_letter(
                                study_enrolment.Cell(p["first_condition"], p["first_topic"])
                            ),
                            "allocation": p["allocation"],
                            "block_index": p["block_index"],
                            "revealed_at": p["revealed_at"],
                        }
                        for p in participants
                    ],
                },
                pseudonyms,
            ),
        )
        # Protocol deviations (Registered Report §2.4, §2.7): logged at the
        # time, by a researcher (pseudonymized) or the platform (null).
        _write_json(
            os.path.join(staging, "deviations.json"),
            _pseudonymize(pdb.list_session_deviations(con, study_id=study_id), pseudonyms),
        )
        # The consent forms as uploaded — the wording each participant's
        # `consent.form_version` refers to. Not the records.
        _write_json(
            os.path.join(staging, "consent_forms.json"),
            _pseudonymize(consent.list_forms(con, study_id, with_spec=True), pseudonyms),
        )
        # The model-stability record: the designated model with every
        # designation (a change carries its reason) and every time the
        # provider was asked which model answers ...
        designated = designated_model.current(con, study_id)
        _write_json(
            os.path.join(staging, "model.json"),
            _pseudonymize(
                {
                    "designated": designated["model"] if designated else None,
                    "designations": designated_model.history(con, study_id),
                    "checks": list(reversed(designated_model.checks(con, study_id))),
                },
                pseudonyms,
            ),
        )
        # ... and the drift-monitoring probe: each probe set as uploaded,
        # and each run with what every commitment set returned, verbatim,
        # so the two rates can be recomputed — or defined otherwise — from
        # the archive alone.
        _write_json(
            os.path.join(staging, "probes.json"),
            _pseudonymize(
                {
                    "rates": {
                        "tension_rate": "items with at least one tension proposed / items "
                        "that returned an answer",
                        "spurious_rate": "controls (expect_tension false) with at least one "
                        "tension proposed / controls that returned an answer",
                    },
                    "sets": drift_probe.list_sets(con, study_id, with_spec=True),
                    "runs": [
                        {**run, "results": drift_probe.results(con, run["id"])}
                        for run in reversed(drift_probe.list_runs(con, study_id))
                    ],
                },
                pseudonyms,
            ),
        )

        # Seal the archive.
        archive_path = os.path.join(output_dir, f"{archive_name}.tar.gz")
        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(staging, arcname=archive_name)

        # The identity map lives NEXT TO the archive, never inside it.
        pseudonym_file = os.path.join(output_dir, f"{archive_name}.pseudonyms.json")
        _write_json(
            pseudonym_file,
            {
                **{str(actor_id): pseudonym for actor_id, pseudonym in pseudonyms.items()},
                # Participant code → the researcher's label for the
                # person. Same rule as the rest of this file: it stays
                # with the research team, never in a deposit.
                "participants": {p["participant_code"]: p["display_name"] for p in participants},
                # The allocation seed: deposited with the registration by
                # the person who set it; kept here, beside the names,
                # never in the archive.
                "allocation_seed": seed or None,
            },
        )

        try:
            with reg.platform_lock:
                audit_log.record(
                    con,
                    action=audit_log.EXPORT_MADE,
                    actor_id=exported_by,
                    subject=os.path.basename(archive_path),
                    study_id=study_id,
                    detail={
                        "kind": "study",
                        "sessions_exported": len(exported),
                        "sessions_failed": len(failed),
                        "names_key": os.path.basename(pseudonym_file),
                        **audit_log.file_facts(archive_path),
                    },
                )
        except Exception:
            # No row, no archive: an export nobody can account for is
            # worse than an export that failed.
            for path in (archive_path, pseudonym_file):
                with contextlib.suppress(OSError):
                    os.remove(path)
            logger.exception(
                "Study export %s removed: its audit row could not be written", study_id
            )
            raise

        return {
            "archive": archive_path,
            "pseudonym_file": pseudonym_file,
            "sessions_exported": exported,
            "sessions_failed": failed,
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _export_one_session(reg, con, session: dict, pseudonyms: dict[int, str], dest: str) -> None:
    """Write one session's directory. Raises on unrecoverable errors;
    the caller records the failure and moves on."""
    os.makedirs(dest, exist_ok=True)

    sid = session["id"]
    token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
    participant = (
        pdb.find_study_participant(con, token["participant_id"])
        if token.get("participant_id") is not None
        else None
    )
    session_out = {
        **{k: v for k, v in session.items() if k != "study_token"},  # a credential
        "topic_title": token.get("topic_title", ""),
        "topic_brief": token.get("topic_brief", ""),
        # Crossover linkage: `participant_code` is the key that ties a
        # person's two sessions together (the per-session actor ids
        # differ by design). None for hand-issued, unenrolled tokens.
        "participant_code": participant["participant_code"] if participant else None,
        "period": token.get("period"),
        "first_condition": participant["first_condition"] if participant else None,
        "first_topic": participant["first_topic"] if participant else None,
        "allocation": participant["allocation"] if participant else None,
    }
    # The application release(s) the session ran under (DMP: each session
    # record carries the release tag). Empty for a session held before 0.22.0.
    session_out["releases"] = pdb.list_session_releases(con, session["id"])
    _write_json(os.path.join(dest, "session.json"), _pseudonymize(session_out, pseudonyms))
    _write_json(
        os.path.join(dest, "deviations.json"),
        _pseudonymize(pdb.list_session_deviations(con, session_id=sid), pseudonyms),
    )
    # The task clock: every pause and every amount of time given back.
    # `text.json`'s `active_elapsed_seconds` is time on the task — net of
    # both — so the wall-clock length of the task is that plus these.
    _write_json(
        os.path.join(dest, "clock.json"),
        _pseudonymize(
            {
                **{
                    k: v
                    for k, v in session_clock.totals(con, sid).items()
                    if k in ("paused_seconds", "pause_count", "time_given_back_seconds")
                },
                "adjustments": session_clock.list_for_session(con, sid),
            },
            pseudonyms,
        ),
    )
    # The administrator's log: every submission, the newest last. The
    # name copied onto each row stays on the server; the id is
    # pseudonymized like every other.
    _write_json(
        os.path.join(dest, "session_log.json"),
        _pseudonymize(
            {
                "form_version": session_log.FORM_VERSION,
                "questions": session_log.QUESTIONS,
                "entries": [
                    {k: v for k, v in entry.items() if k != "logged_by_name"}
                    for entry in session_log.entries(con, sid)
                ],
            },
            pseudonyms,
        ),
    )
    _write_json(
        os.path.join(dest, "text.json"),
        _pseudonymize(pdb.find_study_text_for_session(con, sid), pseudonyms),
    )
    _write_json(
        os.path.join(dest, "surveys.json"),
        _pseudonymize(pdb.list_survey_responses_for_session(con, sid), pseudonyms),
    )

    base_id = session.get("base_id")
    if not base_id:
        # Briefing/tutorial-only session — no dialectic artifacts.
        _write_json(os.path.join(dest, "state.json"), None)
        _write_json(os.path.join(dest, "transcript.json"), [])
        _write_json(os.path.join(dest, "text_snapshots.json"), [])
        _write_json(os.path.join(dest, "editor_events.json"), [])
        _write_json(os.path.join(dest, "integrity.json"), None)
        return

    _write_json(
        os.path.join(dest, "integrity.json"),
        _pseudonymize(compute_base_integrity(base_id), pseudonyms),
    )

    # Raises FileNotFoundError / ValueError on broken bases. A transient
    # hold: a base opened only for the export is closed again once its
    # files are written, so a cohort's export keeps one base open at a
    # time rather than all of them.
    with reg.hold(base_id, transient=True) as handle:
        _export_base(handle.state, dest, sid, pseudonyms)


def _export_base(state, dest: str, sid: int, pseudonyms: dict) -> None:
    """Everything in a session's export that reads the per-base DB."""
    _write_json(os.path.join(dest, "state.json"), state.to_dict())
    _write_json(os.path.join(dest, "transcript.json"), state.get_conversation())
    # The capture log — the input to offline formal analysis. Also
    # present in the DuckDB dump below; written as JSON too so analysis
    # scripts don't need DuckDB, and so `actor_id` is pseudonymized.
    turns = turn_log.list_turns(state.base.con)
    events = turn_log.list_state_events(state.base.con)
    _write_json(os.path.join(dest, "turn_log.json"), _pseudonymize(turns, pseudonyms))
    _write_json(os.path.join(dest, "state_events.json"), _pseudonymize(events, pseudonyms))
    snapshots = study_text.list_snapshots(state.base.con)
    editor_events = study_text.list_editor_events(state.base.con)
    _write_json(os.path.join(dest, "text_snapshots.json"), _pseudonymize(snapshots, pseudonyms))
    _write_json(os.path.join(dest, "editor_events.json"), _pseudonymize(editor_events, pseudonyms))
    logger.info(
        "Exported capture log for session %s: %d turns, %d state events, "
        "%d text snapshots, %d editor events",
        sid,
        len(turns),
        len(events),
        len(snapshots),
        len(editor_events),
    )

    # Consistent MVCC snapshot of the per-base DB (same mechanism as
    # backup.py). Numeric ids inside are unlinkable without
    # platform.actors, which is not exported.
    # `export_database` also puts schema.sql in an order IMPORT DATABASE
    # can load: as DuckDB writes it, a view precedes the view it reads.
    base_dump = os.path.join(dest, "base")
    duckdb_dump.export_database(state.base.con, base_dump)
