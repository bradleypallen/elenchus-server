"""
drift_probe.py — the drift-monitoring probe set, and its runs.

The study's model-stability rules: "a fixed probe set of commitment sets,
drawn from prior case-study material, will be run against the designated
model before each allocation block of sessions and scored on
tension-proposal rate and spurious-contradiction rate. The baseline
distribution will be established from repeated runs before registration.
Drift is flagged when either rate departs from baseline by more than two
baseline standard deviations. A flag triggers documentation and review;
it does not alter the analysis plan." And the session protocol has the
administrator check, before a participant's first session, "that the
pre-block probe run was completed". This module is the probe set, the
runs, the two rates and the flag — from the Study tab, by someone with no
shell on the server.

**The probe set** is a JSON file the study team writes and uploads
(`upload_set`; an upload is in the audit log):

    {"name": "…",
     "message": "That is my position so far.",      (optional)
     "baseline_runs": 10, "drift_sds": 2,           (optional)
     "items": [{"key": "tides-01", "topic": "Kinds of tides",
                "commitments": ["…", "…"], "denials": ["…"],
                "expect_tension": true}, …]}

Each item is a commitment set and says whether a tension is expected in
it: `true` for a set with an incoherence in it, `false` for a **control**
— a set that hangs together, where a tension proposed is a spurious one.

**A run** (`start_run` → `execute`) presents each item to the Elenchus
opponent exactly as a session would — the position already on the board,
`message` as the respondent's turn, the study's prompt and sampling
parameters, the application's configured model — and keeps what came
back verbatim (`probe_results`). An item is run on a scratch in-memory
base that is thrown away. Calls are recorded in `usage` with purpose
`drift_probe`, so the Costs tab shows what probing costs.

**The two rates** (`score`), over the items that returned an answer:

    tension-proposal rate        items on which the opponent proposed at
                                 least one tension ÷ items
    spurious-contradiction rate  controls on which it proposed at least
                                 one ÷ controls  (None without controls)

A tension counts when the opponent's proposal survived `_apply` — when a
participant would have seen it. These are this module's reading of the
two names; the registration says no more than the names, and every
result is stored whole so that another reading can be scored from the
record.

**The baseline** (`baseline`) is the completed runs marked `baseline` for
the same probe set (by SHA-256) and the same designated model; a run is
**flagged** (`judge`) when either rate is more than `drift_sds` baseline
standard deviations from the baseline mean — judged only once the
baseline has its planned `baseline_runs`. A flag raises an alert and
changes nothing else.

**Blocks.** A run made `for` an allocation block carries its number;
`block_runs` is what the roster reads to say whether a participant's
block has had its probe run. Nothing is gated on it: postponing is the
administrator's act.

The module reads and writes the platform database only, except that
`execute` is handed the opponent to call. Callers hold the platform lock
for the synchronous functions; `execute` takes it itself, briefly, for
each write. Timestamps are explicit naive UTC. Rows are never deleted.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import statistics
from datetime import UTC, datetime

from . import alerting, audit_log, designated_model
from .db import platform as pdb
from .dialectical_state import DialecticalState
from .turn_log import EventContext

logger = logging.getLogger(__name__)

PROBE_MESSAGE = "That is my position so far."
DEFAULT_BASELINE_RUNS = 10
DEFAULT_DRIFT_SDS = 2.0
MAX_CONTENT_CHARS = 500_000
MAX_ITEMS = 200
MAX_PROPOSITIONS = 40
MAX_PROPOSITION_CHARS = 500
PURPOSES = ("baseline", "block", "extra")
USAGE_PURPOSE = "drift_probe"
# Items of one run are asked one after another. A run shares the study's
# API key with its sessions, and a key's limit on concurrent connections
# can be small: the first real run of this module, three at a time, lost
# an item to "number of concurrent connections has exceeded your rate
# limit". A probe is in no hurry.
CONCURRENCY = 1
_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")

# Runs this process is executing; a `running` row that is not here was
# orphaned by a restart (`fail_orphans`).
_ACTIVE: set[int] = set()


class ProbeError(ValueError):
    """A request refused, with a sentence for the person at the screen (422)."""


class ProbeConflict(Exception):
    """The request does not fit the state of things (409)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def now_utc() -> datetime:
    """Naive UTC, as every `*_at_utc` here is."""
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(ts: datetime | None) -> str | None:
    return ts.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z") if ts else None


# ─── The probe set ───────────────────────────────────────────────────


def _propositions(value, *, where: str, required: bool) -> list[str]:
    if value is None and not required:
        return []
    if not isinstance(value, list) or (required and not value):
        raise ProbeError(
            f"{where} must be a list of sentences" + (" — at least one." if required else ".")
        )
    if len(value) > MAX_PROPOSITIONS:
        raise ProbeError(f"{where} has more than {MAX_PROPOSITIONS} sentences.")
    out = []
    for p in value:
        text = " ".join(p.split()) if isinstance(p, str) else ""
        if not text or len(text) > MAX_PROPOSITION_CHARS:
            raise ProbeError(
                f"{where}: each entry is one sentence of at most {MAX_PROPOSITION_CHARS} characters."
            )
        out.append(text)
    if len(set(out)) != len(out):
        raise ProbeError(f"{where} repeats a sentence.")
    return out


def parse_set(content) -> dict:
    """Validate a probe-set file's text and return it normalized. Every
    refusal is a sentence the uploader can act on."""
    if not isinstance(content, str) or not content.strip():
        raise ProbeError("The file is empty.")
    if len(content) > MAX_CONTENT_CHARS:
        raise ProbeError("The file is too large for a probe set.")
    try:
        raw = json.loads(content)
    except ValueError as e:
        raise ProbeError(f"The file is not valid JSON: {e}.") from None
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list) or not raw["items"]:
        raise ProbeError('The file must be a JSON object with a list of "items".')
    if len(raw["items"]) > MAX_ITEMS:
        raise ProbeError(f"A probe set has at most {MAX_ITEMS} items.")
    name = " ".join(str(raw.get("name") or "").split())[:200] or "Probe set"
    message = raw.get("message", PROBE_MESSAGE)
    if not isinstance(message, str) or not message.strip() or len(message) > 2000:
        raise ProbeError('"message" is what the respondent says on each item: a short text.')
    runs = raw.get("baseline_runs", DEFAULT_BASELINE_RUNS)
    if isinstance(runs, bool) or not isinstance(runs, int) or not 2 <= runs <= 100:
        raise ProbeError('"baseline_runs" is a whole number from 2 to 100.')
    sds = raw.get("drift_sds", DEFAULT_DRIFT_SDS)
    if isinstance(sds, bool) or not isinstance(sds, (int, float)) or not 0 < sds <= 10:
        raise ProbeError('"drift_sds" is a number above 0, at most 10.')
    items, seen = [], set()
    for n, item in enumerate(raw["items"], 1):
        if not isinstance(item, dict):
            raise ProbeError(f"Item {n} is not an object.")
        key = item.get("key")
        if not isinstance(key, str) or not _KEY.match(key):
            raise ProbeError(
                f'Item {n}: "key" is a short name of letters, digits, dots, dashes or underscores.'
            )
        if key in seen:
            raise ProbeError(f'Two items have the key "{key}".')
        seen.add(key)
        topic = " ".join(str(item.get("topic") or "").split())
        if not topic or len(topic) > 200:
            raise ProbeError(f'Item "{key}": "topic" is the name of what the set is about.')
        if not isinstance(item.get("expect_tension"), bool):
            raise ProbeError(
                f'Item "{key}": "expect_tension" must be true (the set has an incoherence in '
                "it) or false (a control: it hangs together)."
            )
        commitments = _propositions(
            item.get("commitments"), where=f'Item "{key}", commitments', required=True
        )
        denials = _propositions(
            item.get("denials"), where=f'Item "{key}", denials', required=False
        )
        if set(commitments) & set(denials):
            raise ProbeError(f'Item "{key}" both commits to and denies the same sentence.')
        items.append(
            {
                "key": key,
                "topic": topic,
                "commitments": commitments,
                "denials": denials,
                "expect_tension": item["expect_tension"],
            }
        )
    return {
        "name": name,
        "message": message.strip(),
        "baseline_runs": runs,
        "drift_sds": float(sds),
        "items": items,
    }


def canonical(spec: dict) -> str:
    """The set as stored and hashed: one canonical JSON text."""
    return json.dumps(spec, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _set_row(row, *, with_spec: bool = False) -> dict:
    out = {
        "id": row[0],
        "study_id": row[1],
        "name": row[2],
        "sha256": row[3],
        "item_count": row[4],
        "control_count": row[5],
        "uploaded_by": row[7],
        "uploaded_at_utc": row[8],
    }
    if with_spec:
        out["spec"] = json.loads(row[6])
    return out


_SET_COLUMNS = (
    "id, study_id, name, sha256, item_count, control_count, content, uploaded_by, uploaded_at_utc"
)


def current_set(con, study_id: str, *, with_spec: bool = False) -> dict | None:
    """The study's probe set: its newest upload."""
    row = con.execute(
        f"SELECT {_SET_COLUMNS} FROM probe_sets WHERE study_id = ? ORDER BY id DESC LIMIT 1",
        [study_id],
    ).fetchone()
    return _set_row(row, with_spec=with_spec) if row else None


def find_set(con, set_id: int, *, with_spec: bool = False) -> dict | None:
    row = con.execute(f"SELECT {_SET_COLUMNS} FROM probe_sets WHERE id = ?", [set_id]).fetchone()
    return _set_row(row, with_spec=with_spec) if row else None


def list_sets(con, study_id: str, *, with_spec: bool = False) -> list[dict]:
    rows = con.execute(
        f"SELECT {_SET_COLUMNS} FROM probe_sets WHERE study_id = ? ORDER BY id", [study_id]
    ).fetchall()
    return [_set_row(r, with_spec=with_spec) for r in rows]


def upload_set(con, *, study_id: str, content, actor_id: int) -> dict:
    """Store a probe set for a study. The upload and its audit-log row
    are one transaction: no row, no probe set."""
    if pdb.find_study_config(con, study_id) is None:
        raise LookupError("Study not found")
    spec = parse_set(content)
    text = canonical(spec)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    before = current_set(con, study_id)
    if before is not None and before["sha256"] == digest:
        raise ProbeConflict("unchanged", "That is the probe set this study already has.")
    controls = sum(1 for i in spec["items"] if not i["expect_tension"])
    at = now_utc()
    con.execute("BEGIN")
    try:
        set_id = con.execute("SELECT nextval('probe_sets_seq')").fetchone()[0]
        con.execute(
            "INSERT INTO probe_sets (id, study_id, name, sha256, item_count, control_count, "
            "content, uploaded_by, uploaded_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                set_id,
                study_id,
                spec["name"],
                digest,
                len(spec["items"]),
                controls,
                text,
                actor_id,
                at,
            ],
        )
        audit_log.record(
            con,
            action=audit_log.UPLOAD,
            actor_id=actor_id,
            subject=f"probe set for {study_id}",
            study_id=study_id,
            detail={
                "kind": "probe_set",
                "probe_set_id": set_id,
                "name": spec["name"],
                "items": len(spec["items"]),
                "controls": controls,
                "size_bytes": len(text.encode("utf-8")),
                "sha256": digest,
                "replaces": before["sha256"] if before else None,
            },
            at=at,
        )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    log = logger.info if before is None else logger.warning
    log(
        "Probe set uploaded: study=%s id=%d name=%r items=%d controls=%d sha256=%s by actor=%d%s",
        study_id,
        set_id,
        spec["name"],
        len(spec["items"]),
        controls,
        digest,
        actor_id,
        "" if before is None else f" — REPLACES {before['sha256']}; its baseline starts again",
    )
    return find_set(con, set_id)


# ─── Scoring ─────────────────────────────────────────────────────────


def score(results: list[dict]) -> dict:
    """The two rates over the items that returned an answer."""
    ok = [r for r in results if r["outcome"] == "ok"]
    controls = [r for r in ok if not r["expect_tension"]]
    tension_items = sum(1 for r in ok if r["tensions"] > 0)
    spurious_items = sum(1 for r in controls if r["tensions"] > 0)
    return {
        "items_ok": len(ok),
        "items_failed": len(results) - len(ok),
        "tension_items": tension_items,
        "tensions_total": sum(r["tensions"] for r in ok),
        "control_items": len(controls),
        "spurious_items": spurious_items,
        "tension_rate": tension_items / len(ok) if ok else None,
        "spurious_rate": spurious_items / len(controls) if controls else None,
    }


def _stats(values: list[float]) -> dict:
    return {
        "n": len(values),
        "mean": statistics.fmean(values) if values else None,
        "sd": statistics.stdev(values) if len(values) >= 2 else None,
    }


def baseline(con, study_id: str, *, set_sha256: str, model: str, planned: int) -> dict:
    """The baseline distribution: completed runs marked `baseline` for
    this probe set and this designated model."""
    rows = con.execute(
        "SELECT tension_rate, spurious_rate FROM probe_runs WHERE study_id = ? "
        "AND probe_set_sha256 = ? AND model_designated = ? AND purpose = 'baseline' "
        "AND status = 'completed' ORDER BY id",
        [study_id, set_sha256, model],
    ).fetchall()
    return {
        "runs": len(rows),
        "planned": planned,
        "ready": len(rows) >= planned,
        "tension_rate": _stats([r[0] for r in rows if r[0] is not None]),
        "spurious_rate": _stats([r[1] for r in rows if r[1] is not None]),
    }


def judge(rates: dict, base: dict, *, drift_sds: float) -> tuple[bool | None, str]:
    """Whether a run's rates have departed from the baseline: (flagged,
    why). `None` while the baseline is short of its planned runs."""
    if not base["ready"]:
        return None, f"the baseline has {base['runs']} of {base['planned']} runs: not judged yet"
    departed = []
    for name, label in (
        ("tension_rate", "tension-proposal rate"),
        ("spurious_rate", "spurious-contradiction rate"),
    ):
        value, stats = rates.get(name), base[name]
        if value is None or stats["mean"] is None or stats["sd"] is None:
            continue
        if abs(value - stats["mean"]) > drift_sds * stats["sd"] + 1e-12:
            departed.append(
                f"{label} {value:.2f} against a baseline of {stats['mean']:.2f} "
                f"(SD {stats['sd']:.2f})"
            )
    if departed:
        return True, f"more than {drift_sds:g} baseline SDs away: " + "; ".join(departed)
    return False, f"within {drift_sds:g} baseline SDs on both rates"


# ─── Runs ────────────────────────────────────────────────────────────

_RUN_COLUMNS = (
    "id, study_id, probe_set_id, probe_set_sha256, purpose, block, model_designated, "
    "model_requested, models_reported, temperature, prompt_name, prompt_version, prompt_sha256, "
    "elenchus_version, status, items_total, items_ok, items_failed, tension_items, "
    "tensions_total, control_items, spurious_items, tension_rate, spurious_rate, flagged, "
    "flag_detail, error, started_by, started_at_utc, finished_at_utc"
)
_RUN_KEYS = [c.strip() for c in _RUN_COLUMNS.split(",")]


def _run_row(row) -> dict:
    out = dict(zip(_RUN_KEYS, row, strict=True))
    try:
        out["models_reported"] = json.loads(out["models_reported"] or "[]")
    except ValueError:
        out["models_reported"] = []
    return out


def find_run(con, run_id: int) -> dict | None:
    row = con.execute(f"SELECT {_RUN_COLUMNS} FROM probe_runs WHERE id = ?", [run_id]).fetchone()
    return _run_row(row) if row else None


def list_runs(con, study_id: str, *, limit: int | None = None) -> list[dict]:
    """A study's runs, newest first — the record as stored."""
    rows = con.execute(
        f"SELECT {_RUN_COLUMNS} FROM probe_runs WHERE study_id = ? ORDER BY id DESC"
        + (f" LIMIT {int(limit)}" if limit else ""),
        [study_id],
    ).fetchall()
    return [_run_row(r) for r in rows]


_RESULT_COLUMNS = (
    "id, run_id, item_key, expect_tension, outcome, tensions, new_tensions, raw_text, "
    "parse_strategy, response_model, request_id, latency_ms, prompt_tokens, "
    "completion_tokens, error, at_utc"
)
_RESULT_KEYS = [c.strip() for c in _RESULT_COLUMNS.split(",")]


def results(con, run_id: int) -> list[dict]:
    """What each commitment set of a run returned, in the order stored."""
    rows = con.execute(
        f"SELECT {_RESULT_COLUMNS} FROM probe_results WHERE run_id = ? ORDER BY id", [run_id]
    ).fetchall()
    out = []
    for r in rows:
        item = dict(zip(_RESULT_KEYS, r, strict=True))
        try:
            item["new_tensions"] = json.loads(item["new_tensions"] or "[]")
        except ValueError:
            item["new_tensions"] = []
        out.append(item)
    return out


def fail_orphans(con) -> int:
    """Mark runs left `running` by a restart as interrupted. Returns how
    many. Called before a run starts and when runs are listed."""
    rows = con.execute("SELECT id FROM probe_runs WHERE status = 'running'").fetchall()
    stale = [r[0] for r in rows if r[0] not in _ACTIVE]
    for run_id in stale:
        con.execute(
            "UPDATE probe_runs SET status = 'interrupted', finished_at_utc = ?, "
            "error = 'the server restarted while this run was under way' WHERE id = ?",
            [now_utc(), run_id],
        )
        logger.warning("Probe run %d was interrupted by a restart", run_id)
    return len(stale)


def busy() -> bool:
    return bool(_ACTIVE)


def start_run(
    con,
    *,
    study_id: str,
    purpose: str,
    block: int | None,
    actor_id: int,
    configured: str,
    temperature: float | None,
    prompt: tuple[str, str, str],
    elenchus_version: str,
) -> dict:
    """Open a run: check that it can be made, write its row as `running`
    and claim the process's one probe slot. The caller then schedules
    `execute`. `prompt` is (name, sha256, version) of the Elenchus system
    prompt in force."""
    if pdb.find_study_config(con, study_id) is None:
        raise LookupError("Study not found")
    if purpose not in PURPOSES:
        raise ProbeError("A run is a baseline run, a run for a block, or an extra one.")
    if purpose == "block":
        if isinstance(block, bool) or not isinstance(block, int) or not 1 <= block <= 10_000:
            raise ProbeError("Say which allocation block the run is for: 1, 2, 3, …")
    else:
        block = None
    pset = current_set(con, study_id)
    if pset is None:
        raise ProbeConflict("no_set", "This study has no probe set yet: upload one first.")
    designated = designated_model.current(con, study_id)
    if designated is None:
        raise ProbeConflict(
            "not_designated",
            "Designate the study's model first: the probe set is run against it.",
        )
    if purpose != "extra" and (configured or "") != designated["model"]:
        raise ProbeConflict(
            "model_not_set",
            f"The application is set to `{configured or 'nothing'}`, not the designated "
            f"`{designated['model']}`. A baseline or pre-block run is made on the designated "
            "model; an extra run can be made on any.",
        )
    fail_orphans(con)
    if _ACTIVE:
        raise ProbeConflict("busy", "A probe run is already under way: wait for it to finish.")
    name, sha, version = prompt
    run_id = con.execute(
        "INSERT INTO probe_runs (study_id, probe_set_id, probe_set_sha256, purpose, block, "
        "model_designated, model_requested, models_reported, temperature, prompt_name, "
        "prompt_version, prompt_sha256, elenchus_version, status, items_total, items_ok, "
        "items_failed, tension_items, tensions_total, control_items, spurious_items, "
        "flag_detail, error, started_by, started_at_utc) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?, ?, ?, 'running', ?, 0, 0, 0, 0, 0, 0, "
        "'', '', ?, ?) RETURNING id",
        [
            study_id,
            pset["id"],
            pset["sha256"],
            purpose,
            block,
            designated["model"],
            configured or "",
            temperature,
            name,
            version,
            sha,
            elenchus_version,
            pset["item_count"],
            actor_id,
            now_utc(),
        ],
    ).fetchone()[0]
    _ACTIVE.add(run_id)
    logger.info(
        "Probe run started: id=%d study=%s purpose=%s block=%s set=%s items=%d designated=%s "
        "requested=%s prompt=%s by actor=%d",
        run_id,
        study_id,
        purpose,
        block,
        pset["sha256"][:12],
        pset["item_count"],
        designated["model"],
        configured,
        version,
        actor_id,
    )
    return find_run(con, run_id)


async def _probe_item(item: dict, message: str, *, opponent, actor_id: int) -> dict:
    """Present one commitment set to the opponent on a scratch base and
    return what came back. Never raises."""
    out = {
        "item_key": item["key"],
        "expect_tension": item["expect_tension"],
        "outcome": "error",
        "tensions": 0,
        "new_tensions": [],
        "raw_text": "",
        "parse_strategy": "",
        "response_model": "",
        "request_id": "",
        "latency_ms": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "error": "",
    }
    state = None
    try:
        state = DialecticalState.create(":memory:", item["topic"])
        seeded = EventContext(source="direct")
        for sentence in item["commitments"]:
            state.commit(sentence, event=seeded)
        for sentence in item["denials"]:
            state.deny(sentence, event=seeded)
        try:
            await opponent.async_respond(
                message, state, actor_id=actor_id, base_id=None, purpose=USAGE_PURPOSE
            )
            after = state.to_dict()
            proposed = list(after["tensions"]) + list(after["queued_tensions"])
            out.update(outcome="ok", tensions=len(proposed), new_tensions=proposed)
        except Exception as exc:  # the call failed, or its answer could not be applied
            out.update(outcome="llm_error", error=f"{type(exc).__name__}: {exc}"[:500])
        row = state.base.con.execute(
            "SELECT raw_text, parse_strategy, response_model, request_id, latency_ms, "
            "prompt_tokens, completion_tokens FROM turn_log ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row:
            out.update(
                raw_text=row[0] or "",
                parse_strategy=row[1] or "",
                response_model=row[2] or "",
                request_id=row[3] or "",
                latency_ms=int(row[4] or 0),
                prompt_tokens=int(row[5] or 0),
                completion_tokens=int(row[6] or 0),
            )
    except Exception as exc:
        out.update(outcome="error", error=f"{type(exc).__name__}: {exc}"[:500])
        logger.exception("Probe item %s could not be run", item.get("key"))
    finally:
        if state is not None:
            try:
                state.base.con.close()
            except Exception:
                logger.debug("closing a probe item's scratch base failed")
    return out


def record_result(con, run_id: int, result: dict) -> None:
    con.execute(
        "INSERT INTO probe_results (run_id, item_key, expect_tension, outcome, tensions, "
        "new_tensions, raw_text, parse_strategy, response_model, request_id, latency_ms, "
        "prompt_tokens, completion_tokens, error, at_utc) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            run_id,
            result["item_key"],
            result["expect_tension"],
            result["outcome"],
            result["tensions"],
            json.dumps(result["new_tensions"], default=str),
            result["raw_text"],
            result["parse_strategy"],
            result["response_model"],
            result["request_id"],
            result["latency_ms"],
            result["prompt_tokens"],
            result["completion_tokens"],
            result["error"],
            now_utc(),
        ],
    )
    con.execute(
        "UPDATE probe_runs SET items_ok = items_ok + ?, items_failed = items_failed + ? "
        "WHERE id = ?",
        [1 if result["outcome"] == "ok" else 0, 0 if result["outcome"] == "ok" else 1, run_id],
    )


def finish_run(con, run_id: int, *, error: str = "") -> dict:
    """Score a run from its stored results, judge it against the
    baseline, close its row and raise what needs raising."""
    run = find_run(con, run_id)
    done = results(con, run_id)
    rates = score(done)
    complete = not error and rates["items_ok"] == run["items_total"] and rates["items_failed"] == 0
    status = "completed" if complete else "incomplete"
    reported = []
    for r in done:
        seen = r["response_model"] or (run["model_requested"] if r["outcome"] == "ok" else "")
        if seen and seen not in reported:
            reported.append(seen)
    flagged, detail = None, ""
    if complete and run["purpose"] != "baseline":
        spec = find_set(con, run["probe_set_id"], with_spec=True)["spec"]
        base = baseline(
            con,
            run["study_id"],
            set_sha256=run["probe_set_sha256"],
            model=run["model_designated"],
            planned=spec["baseline_runs"],
        )
        flagged, detail = judge(rates, base, drift_sds=spec["drift_sds"])
    con.execute(
        "UPDATE probe_runs SET status = ?, models_reported = ?, items_ok = ?, items_failed = ?, "
        "tension_items = ?, tensions_total = ?, control_items = ?, spurious_items = ?, "
        "tension_rate = ?, spurious_rate = ?, flagged = ?, flag_detail = ?, error = ?, "
        "finished_at_utc = ? WHERE id = ?",
        [
            status,
            json.dumps(reported),
            rates["items_ok"],
            rates["items_failed"],
            rates["tension_items"],
            rates["tensions_total"],
            rates["control_items"],
            rates["spurious_items"],
            rates["tension_rate"],
            rates["spurious_rate"],
            flagged,
            detail,
            (error or "")[:500],
            now_utc(),
            run_id,
        ],
    )
    _ACTIVE.discard(run_id)
    run = find_run(con, run_id)
    other = [m for m in reported if m != run["model_designated"]]
    log = logger.warning if (flagged or other or not complete) else logger.info
    log(
        "Probe run finished: id=%d study=%s purpose=%s block=%s status=%s ok=%d failed=%d "
        "tension_rate=%s spurious_rate=%s flagged=%s reported=%s (%s)",
        run_id,
        run["study_id"],
        run["purpose"],
        run["block"],
        status,
        rates["items_ok"],
        rates["items_failed"],
        rates["tension_rate"],
        rates["spurious_rate"],
        flagged,
        reported,
        detail or "-",
    )
    try:
        if flagged:
            alerting.dispatch(
                alerting.Alert(
                    severity=alerting.Severity.HIGH,
                    category="study.probe_drift",
                    subject=f"Drift flagged by the probe set for {run['study_id']}",
                    body=(
                        f"Probe run {run_id} is {detail}. A flag calls for documentation and "
                        "review; it does not change the analysis plan and nothing has been "
                        "stopped. The Study tab shows the run."
                    ),
                    metadata={"study_id": run["study_id"], "run_id": run_id},
                )
            )
        if other and run["purpose"] != "extra":
            alerting.dispatch(
                alerting.Alert(
                    severity=alerting.Severity.HIGH,
                    category="study.probe_model_differs",
                    subject=f"The probe run for {run['study_id']} was answered by "
                    f"{', '.join(other)}, not the designated {run['model_designated']}",
                    body=(
                        "The provider reported a model identifier other than the study's "
                        "designated one during a probe run. Do not run a session until the "
                        "Study tab shows the designated model as active."
                    ),
                    metadata={"study_id": run["study_id"], "run_id": run_id, "reported": other},
                )
            )
    except Exception:
        logger.exception("probe-run alert failed; continuing")
    return run


async def execute(run_id: int, *, opponent, reg) -> dict | None:
    """Run every item of a started run and close it. `reg` is the
    registry (for the platform connection and its lock). It does not
    raise for anything that goes wrong with the run: the row is closed as
    `incomplete` with the error on it. If the task itself is cancelled
    (the server is stopping) the row is left `running` and the slot is
    released, and `fail_orphans` marks it interrupted when it is next
    looked at."""
    con = reg.platform_con()
    error = ""
    try:
        try:
            run = find_run(con, run_id)
            spec = find_set(con, run["probe_set_id"], with_spec=True)["spec"]
            gate = asyncio.Semaphore(CONCURRENCY)

            async def one(item: dict) -> None:
                async with gate:
                    result = await _probe_item(
                        item, spec["message"], opponent=opponent, actor_id=run["started_by"]
                    )
                with reg.platform_lock:
                    record_result(con, run_id, result)

            # With CONCURRENCY = 1 this is one call at a time, in order.
            await asyncio.gather(*(one(item) for item in spec["items"]))
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:500]
            logger.exception("Probe run %d failed", run_id)
        try:
            with reg.platform_lock:
                return finish_run(con, run_id, error=error)
        except Exception:
            logger.exception("Probe run %d could not be closed", run_id)
            return None
    finally:
        _ACTIVE.discard(run_id)


# ─── What the Study tab reads ────────────────────────────────────────


def block_runs(con, study_id: str) -> dict[int, dict]:
    """For each allocation block that has had one: its newest completed
    pre-block run (on the study's current probe set or an earlier one)."""
    out: dict[int, dict] = {}
    for run in reversed(list_runs(con, study_id)):
        if run["purpose"] == "block" and run["status"] == "completed" and run["block"]:
            out[int(run["block"])] = run
    return out


def describe_run(run: dict, names: dict[int, str] | None = None) -> dict:
    """A run for the screen: UTC strings and the starter's name."""
    return {
        **{k: v for k, v in run.items() if k not in ("started_by",)},
        "started_at_utc": _iso(run["started_at_utc"]),
        "finished_at_utc": _iso(run["finished_at_utc"]),
        "started_by": (names or {}).get(run["started_by"], ""),
        "model_differs": [m for m in run["models_reported"] if m != run["model_designated"]],
    }


def panel(con, study_id: str, *, runs_shown: int = 30) -> dict:
    """Everything the Study tab's probe card shows for a study."""
    fail_orphans(con)
    pset = current_set(con, study_id, with_spec=True)
    designated = designated_model.current(con, study_id)
    names = {
        r[0]: r[1] or "" for r in con.execute("SELECT id, display_name FROM actors").fetchall()
    }
    runs = list_runs(con, study_id, limit=runs_shown)
    base = None
    if pset is not None and designated is not None:
        base = baseline(
            con,
            study_id,
            set_sha256=pset["sha256"],
            model=designated["model"],
            planned=pset["spec"]["baseline_runs"],
        )
    return {
        "study_id": study_id,
        "set": (
            {
                "id": pset["id"],
                "name": pset["name"],
                "sha256": pset["sha256"],
                "items": pset["item_count"],
                "controls": pset["control_count"],
                "message": pset["spec"]["message"],
                "baseline_runs": pset["spec"]["baseline_runs"],
                "drift_sds": pset["spec"]["drift_sds"],
                "uploaded_by": names.get(pset["uploaded_by"], ""),
                "uploaded_at_utc": _iso(pset["uploaded_at_utc"]),
                "earlier_sets": len(list_sets(con, study_id)) - 1,
            }
            if pset
            else None
        ),
        "baseline": base,
        "runs": [describe_run(r, names) for r in runs],
        "blocks": {
            str(block): {
                "run_id": run["id"],
                "finished_at_utc": _iso(run["finished_at_utc"]),
                "flagged": run["flagged"],
            }
            for block, run in block_runs(con, study_id).items()
        },
        "busy": busy(),
        "defaults": {
            "baseline_runs": DEFAULT_BASELINE_RUNS,
            "drift_sds": DEFAULT_DRIFT_SDS,
            "message": PROBE_MESSAGE,
        },
    }
