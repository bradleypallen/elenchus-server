"""
designated_model.py — a study's one model, and whether it is the one answering.

The study's model-stability rules name **one fixed identifier** for all
dialogue inference in both conditions — "no floating alias and no preview
model" — and the session protocol has the administrator "check in the
application that the designated model identifier is active" before a
participant's first session, and act when "the application reports a
different model identifier". Until this module the model was a runtime
setting and nothing more: the application knew what it was set to, never
what a study was supposed to run on.

- **Designation** (`designate`, table `study_model_designations`): the
  identifier a study runs on. One row per designation, the newest counts,
  nothing is updated or deleted. The first needs no reason; **a change is a
  documented protocol event and must say why** (a forced migration to a
  successor, a correction before enrolment).
- **Active** (`status`) is three things at once: a model is designated, the
  application is set to exactly that identifier, and the provider — asked
  since, under that setting — reported exactly that identifier. The last
  comes from a *check* (`record_check`: one minimal call from the Study
  tab) or a probe run (drift_probe.py). A name the provider resolves to a
  different identifier is a floating alias, and the status says so.
- **A session answered by another model** (`watch`) is caught when it
  happens: the usage recorder hands every successful call here, and a call
  in a study session that the provider reports under an identifier other
  than the designated one logs a `model_mismatch` deviation on that
  session — once per identifier — and raises a HIGH alert (its own
  category per session, so two sessions are two alerts). It never
  raises: a fault here must not cost a participant their turn.
- **A session opened while the application is set to another model**
  (`warn_if_not_set`) raises the same kind of alert before anything is sent.

Nothing here stops a session. The protocol's instruction — postpone, or
end the session before the task starts — is the administrator's, and the
application's part is to make the fact impossible to miss.

The module reads and writes the platform database only; callers hold the
platform lock. Timestamps are explicit naive UTC. A study without a
designated model behaves exactly as before.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from . import alerting
from .db import platform as pdb

logger = logging.getLogger(__name__)

MODEL_MAX_CHARS = 200
# A change of the designated model has to say why.
REASON_MIN_CHARS = 10
REASON_MAX_CHARS = 1000
MISMATCH_KIND = "model_mismatch"

# What the Study tab shows; one of these is `status()["state"]`.
STATE_NONE = "none"  # no model designated
STATE_NOT_SET = "not_set"  # the application is set to something else
STATE_UNVERIFIED = "unverified"  # set, but the provider has not been asked since
STATE_DIFFERS = "differs"  # asked, and the provider reported another identifier
STATE_ACTIVE = "active"


class ModelError(ValueError):
    """A request refused, with a sentence for the person at the screen (422)."""


class ModelConflict(Exception):
    """The request does not fit the state of things (409)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def now_utc() -> datetime:
    """Naive UTC, as every `*_at_utc` here is."""
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(ts: datetime | None) -> str | None:
    return ts.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z") if ts else None


def validate_model(model) -> str:
    text = (model or "").strip() if isinstance(model, str) else ""
    if not text:
        raise ModelError("Give the model's identifier, exactly as the provider names it.")
    if len(text) > MODEL_MAX_CHARS or any(ch.isspace() for ch in text):
        raise ModelError("A model identifier is one word, with no spaces.")
    return text


def validate_reason(reason, *, required: bool) -> str:
    text = " ".join((reason or "").split())
    if len(text) > REASON_MAX_CHARS:
        raise ModelError(f"Keep the reason under {REASON_MAX_CHARS} characters.")
    if required and len(text) < REASON_MIN_CHARS:
        raise ModelError(
            "Changing a study's designated model is a documented protocol event: "
            "say why, in a sentence."
        )
    return text


# ─── Designation ─────────────────────────────────────────────────────


def _designation(row) -> dict:
    return {
        "id": row[0],
        "study_id": row[1],
        "model": row[2],
        "reason": row[3],
        "set_by": row[4],
        "set_at_utc": row[5],
    }


def history(con, study_id: str) -> list[dict]:
    """Every designation for a study, oldest first — the record as stored."""
    rows = con.execute(
        "SELECT id, study_id, model, reason, set_by, set_at_utc FROM study_model_designations "
        "WHERE study_id = ? ORDER BY id",
        [study_id],
    ).fetchall()
    return [_designation(r) for r in rows]


def current(con, study_id: str | None) -> dict | None:
    """The study's designated model: its newest designation, or None."""
    if not study_id:
        return None
    row = con.execute(
        "SELECT id, study_id, model, reason, set_by, set_at_utc FROM study_model_designations "
        "WHERE study_id = ? ORDER BY id DESC LIMIT 1",
        [study_id],
    ).fetchone()
    return _designation(row) if row else None


def designate(con, *, study_id: str, model, actor_id: int, reason: str = "") -> dict:
    """Name the model a study runs on. Changing it afterwards needs a
    reason, and designating the same identifier again is refused."""
    if pdb.find_study_config(con, study_id) is None:
        raise LookupError("Study not found")
    name = validate_model(model)
    before = current(con, study_id)
    if before is not None and before["model"] == name:
        raise ModelConflict("unchanged", f"`{name}` is already this study's designated model.")
    why = validate_reason(reason, required=before is not None)
    con.execute(
        "INSERT INTO study_model_designations (study_id, model, reason, set_by, set_at_utc) "
        "VALUES (?, ?, ?, ?, ?)",
        [study_id, name, why, actor_id, now_utc()],
    )
    if before is None:
        logger.info(
            "Designated model set: study=%s model=%s by actor=%d", study_id, name, actor_id
        )
    else:
        # A change of model in a study is rare and consequential: make it
        # as visible in the journal as it is in the record.
        logger.warning(
            "DESIGNATED MODEL CHANGED: study=%s from=%s to=%s by actor=%d reason=%r",
            study_id,
            before["model"],
            name,
            actor_id,
            why,
        )
    return current(con, study_id)


# ─── Asking the provider ─────────────────────────────────────────────


def record_check(
    con,
    *,
    study_id: str,
    actor_id: int,
    requested: str,
    reported: str,
    ok: bool,
    error: str = "",
    request_id: str = "",
) -> dict:
    """Store the answer to "which model is answering?": one minimal call
    made under the application's current setting. `reported` is what the
    provider said it used (the requested name where a provider reports
    none); a failed call is stored as such."""
    designated = current(con, study_id)
    if designated is None:
        raise ModelConflict("not_designated", "This study has no designated model yet.")
    seen = (reported or requested or "") if ok else ""
    outcome = "failed" if not ok else ("match" if seen == designated["model"] else "differs")
    row = con.execute(
        "INSERT INTO model_checks (study_id, model_designated, model_requested, model_reported, "
        "outcome, error, request_id, checked_by, checked_at_utc) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        [
            study_id,
            designated["model"],
            requested or "",
            seen,
            outcome,
            (error or "")[:500],
            request_id or "",
            actor_id,
            now_utc(),
        ],
    ).fetchone()
    log = logger.info if outcome == "match" else logger.warning
    log(
        "Model check: study=%s id=%d designated=%s requested=%s reported=%s outcome=%s by actor=%d",
        study_id,
        row[0],
        designated["model"],
        requested,
        seen or "-",
        outcome,
        actor_id,
    )
    return checks(con, study_id, limit=1)[0]


def checks(con, study_id: str, *, limit: int | None = None) -> list[dict]:
    """A study's model checks, newest first — the record as stored."""
    rows = con.execute(
        "SELECT id, study_id, model_designated, model_requested, model_reported, outcome, "
        "error, request_id, checked_by, checked_at_utc FROM model_checks "
        "WHERE study_id = ? ORDER BY id DESC" + (f" LIMIT {int(limit)}" if limit else ""),
        [study_id],
    ).fetchall()
    return [
        {
            "id": r[0],
            "study_id": r[1],
            "model_designated": r[2],
            "model_requested": r[3],
            "model_reported": r[4],
            "outcome": r[5],
            "error": r[6],
            "request_id": r[7],
            "checked_by": r[8],
            "checked_at_utc": r[9],
        }
        for r in rows
    ]


def latest_verification(con, study_id: str) -> dict | None:
    """The last time the provider was asked on this study's behalf from
    the Study tab — a model check or a probe run, whichever is newer:
    what was designated and requested then, and what came back."""
    found: list[dict] = []
    check = con.execute(
        "SELECT model_designated, model_requested, model_reported, outcome, checked_at_utc "
        "FROM model_checks WHERE study_id = ? AND outcome <> 'failed' ORDER BY id DESC LIMIT 1",
        [study_id],
    ).fetchone()
    if check:
        found.append(
            {
                "source": "check",
                "designated": check[0],
                "requested": check[1],
                "reported": [check[2]] if check[2] else [],
                "at_utc": check[4],
            }
        )
    run = con.execute(
        "SELECT model_designated, model_requested, models_reported, finished_at_utc "
        "FROM probe_runs WHERE study_id = ? AND finished_at_utc IS NOT NULL AND items_ok > 0 "
        "ORDER BY id DESC LIMIT 1",
        [study_id],
    ).fetchone()
    if run:
        try:
            reported = json.loads(run[2]) if run[2] else []
        except ValueError:
            reported = []
        found.append(
            {
                "source": "probe",
                "designated": run[0],
                "requested": run[1],
                "reported": reported,
                "at_utc": run[3],
            }
        )
    if not found:
        return None
    newest = max(found, key=lambda v: v["at_utc"])
    newest["matches"] = bool(newest["reported"]) and all(
        m == newest["designated"] for m in newest["reported"]
    )
    return newest


def status(con, study_id: str, *, configured: str) -> dict:
    """Whether the designated model is active, and if not, why — in a
    sentence the Study tab shows as it stands."""
    designated = current(con, study_id)
    out = {
        "study_id": study_id,
        "designated": designated["model"] if designated else None,
        "designated_at_utc": _iso(designated["set_at_utc"]) if designated else None,
        "configured": configured or "",
        "verified": None,
        "active": False,
    }
    if designated is None:
        return {
            **out,
            "state": STATE_NONE,
            "message": "No model is designated for this study: nothing checks which model "
            "its sessions run on.",
        }
    model = designated["model"]
    if (configured or "") != model:
        return {
            **out,
            "state": STATE_NOT_SET,
            "message": f"The application is set to `{configured or 'nothing'}`, not the "
            f"designated `{model}`. An administrator changes it in Settings (the gear icon). "
            "Do not run a session until this says active.",
        }
    seen = latest_verification(con, study_id)
    if seen is not None:
        out["verified"] = {
            "source": seen["source"],
            "at_utc": _iso(seen["at_utc"]),
            "reported": seen["reported"],
        }
    asked_since = (
        seen is not None
        and seen["designated"] == model
        and seen["requested"] == configured
        and seen["at_utc"] >= designated["set_at_utc"]
    )
    if not asked_since:
        return {
            **out,
            "state": STATE_UNVERIFIED,
            "message": f"The application is set to the designated `{model}`, but the provider "
            "has not been asked since. Press Check now.",
        }
    if not seen["matches"]:
        other = ", ".join(f"`{m}`" for m in seen["reported"] if m != model) or "nothing"
        return {
            **out,
            "state": STATE_DIFFERS,
            "message": f"Asked for `{model}`, the provider reported {other}. A name the "
            "provider answers under another identifier is a floating alias: designate the "
            "identifier it reports, and set the application to it. Do not run a session "
            "until this says active.",
        }
    return {
        **out,
        "active": True,
        "state": STATE_ACTIVE,
        "message": f"Active: the application is set to `{model}` and the provider reported it.",
    }


def describe_history(con, study_id: str) -> list[dict]:
    """The designations for the screen: names and UTC strings."""
    rows = con.execute(
        "SELECT d.model, d.reason, d.set_at_utc, a.display_name FROM study_model_designations d "
        "LEFT JOIN actors a ON a.id = d.set_by WHERE d.study_id = ? ORDER BY d.id",
        [study_id],
    ).fetchall()
    return [
        {"model": r[0], "reason": r[1], "set_at_utc": _iso(r[2]), "set_by": r[3] or ""}
        for r in rows
    ]


# ─── Watching the sessions ───────────────────────────────────────────


def study_session_of_actor(con, actor_id: int | None) -> tuple[str, int | None] | None:
    """(study_id, session_id) when `actor_id` is a study link's own actor
    — each link has one — else None."""
    if actor_id is None:
        return None
    row = con.execute(
        "SELECT study_id, session_id FROM participant_session_tokens "
        "WHERE actor_id = ? AND study_id IS NOT NULL ORDER BY issued_at DESC LIMIT 1",
        [actor_id],
    ).fetchone()
    return (row[0], row[1]) if row else None


def session_models(con, study_id: str, actor_id: int) -> dict | None:
    """For a roster row: the identifiers the provider reported for a
    session's calls against the study's designated model. None when the
    study has none designated."""
    designated = current(con, study_id)
    if designated is None:
        return None
    rows = con.execute(
        "SELECT COALESCE(NULLIF(response_model, ''), model) AS m, MIN(id) FROM usage "
        "WHERE actor_id = ? AND category = 'success' GROUP BY m ORDER BY MIN(id)",
        [actor_id],
    ).fetchall()
    reported = [r[0] for r in rows if r[0]]
    return {
        "designated": designated["model"],
        "reported": reported,
        "differs": [m for m in reported if m != designated["model"]],
    }


def watch(con, *, actor_id: int | None, requested: str, reported: str) -> dict | None:
    """Called for every successful call the server makes. If the call
    belongs to a study session and the provider reported an identifier
    other than the study's designated model, log a deviation on the
    session (once per identifier) and raise an alert. Returns what it
    logged, or None. Never raises."""
    try:
        where = study_session_of_actor(con, actor_id)
        if where is None:
            return None
        study_id, session_id = where
        designated = current(con, study_id)
        seen = reported or requested or ""
        if designated is None or not seen or seen == designated["model"]:
            return None
        marker = f"`{seen}`"
        if session_id is not None:
            already = con.execute(
                "SELECT 1 FROM session_deviations WHERE session_id = ? AND kind = ? "
                "AND instr(note, ?) > 0 LIMIT 1",
                [session_id, MISMATCH_KIND, marker],
            ).fetchone()
            if already:
                return None
            pdb.create_session_deviation(
                con,
                session_id=session_id,
                kind=MISMATCH_KIND,
                note=f"the provider reported {marker} for a call in this session; the "
                f"study's designated model is `{designated['model']}`",
                logged_by=None,
            )
        logger.warning(
            "MODEL MISMATCH in a study session: study=%s session=%s designated=%s "
            "requested=%s reported=%s",
            study_id,
            session_id,
            designated["model"],
            requested,
            seen,
        )
        alerting.dispatch(
            alerting.Alert(
                severity=alerting.Severity.HIGH,
                # One category per session: the dispatcher coalesces alerts
                # of a category within its window, and a second session
                # going wrong minutes after the first must not be swallowed.
                category=f"study.model_mismatch.session_{session_id}",
                subject=f"A session of {study_id} was answered by {seen}, "
                f"not the designated {designated['model']}",
                body=(
                    "The provider reported a model identifier other than the study's "
                    "designated one for a call in a study session. The session protocol: "
                    "end the session before the task starts if possible, and tell the PI "
                    "the same day. A deviation has been logged on the session; the Study "
                    "tab shows it on the session's row."
                ),
                metadata={
                    "study_id": study_id,
                    "session_id": session_id,
                    "designated": designated["model"],
                    "requested": requested,
                    "reported": seen,
                },
            )
        )
        return {"study_id": study_id, "session_id": session_id, "reported": seen}
    except Exception:
        logger.exception("designated-model watch failed; continuing")
        return None


def warn_if_not_set(con, study_id: str | None, *, configured: str) -> bool:
    """Called when a study session is opened: if the application is set
    to a model other than the study's designated one, say so loudly
    before anything is sent. True if it warned. Never raises."""
    try:
        designated = current(con, study_id)
        if designated is None or (configured or "") == designated["model"]:
            return False
        logger.warning(
            "A session of study %s was opened while the application is set to %s, not the "
            "designated %s",
            study_id,
            configured or "-",
            designated["model"],
        )
        alerting.dispatch(
            alerting.Alert(
                severity=alerting.Severity.HIGH,
                category="study.model_not_designated",
                subject=f"A session of {study_id} was opened while the application is set "
                f"to {configured or 'no model'}, not the designated {designated['model']}",
                body=(
                    "A participant has opened a session of a study whose designated model "
                    "is not the one the application is set to. An administrator sets the "
                    "model in Settings (the gear icon); the Study tab shows whether the "
                    "designated model is active. The session protocol: postpone, or end "
                    "the session before the task starts."
                ),
                metadata={
                    "study_id": study_id,
                    "designated": designated["model"],
                    "configured": configured or "",
                },
            )
        )
        return True
    except Exception:
        logger.exception("designated-model check at session open failed; continuing")
        return False
