"""
server.py — Elenchus web server

FastAPI app that:
- Serves a static HTML/JS frontend
- Manages dialectical states in DuckDB files
- Proxies LLM oracle calls through the Anthropic SDK
- Supports creating, listing, resuming, and exporting dialectics

Run: elenchus
Or:  uvicorn elenchus.server:app --reload
"""

import asyncio
import contextlib
import logging
import os
import sys
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

from . import __version__ as elenchus_version
from . import alerting as alerting_mod
from . import (
    answer_format,
    audit_log,
    auth,
    backup_schedule,
    consent,
    content_access,
    coverage_checklist,
    designated_model,
    drift_probe,
    interview_transcripts,
    invites,
    judge_consent,
    link_codes,
    log_redaction,
    material_review,
    notice,
    open_release,
    participant_page,
    prompts,
    public_url,
    reply_structure,
    research_export,
    secretbox,
    session_clock,
    session_log,
    study_enrolment,
    study_log,
    study_text,
    text_judging,
    turn_log,
    withdrawal,
)
from . import audit as audit_mod
from . import backup as backup_mod
from . import cost_ledger as cost_ledger_mod
from . import costs as costs_mod
from . import email_service as email_service_mod
from . import integrity as integrity_mod
from . import provider_report as provider_report_mod
from .db import get_registry, init_registry
from .db import platform as pdb
from .db.registry import SWEEP_INTERVAL_SECONDS, sanitize_base_name
from .dialectical_state import DialecticalState
from .llm_client import ChatCategory, configured_limits
from .material_base import QuerySyntaxError
from .opponent import DEFAULT_MODEL, LLMCallError, Opponent
from .pdf_report import generate_pdf_report
from .turn_log import EventContext

logger = logging.getLogger(__name__)

# ── Config ──

DATA_DIR = os.environ.get("ELENCHUS_DATA", "./dialectics")
os.makedirs(DATA_DIR, exist_ok=True)

# Initialize the process-wide DBRegistry. This must happen before any
# route handler runs. The registry owns DuckDB connection lifecycle;
# direct `duckdb.connect` calls outside the registry are forbidden.
init_registry(DATA_DIR)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    # First, before any request is served: credentials in addresses are
    # masked in the request log. The links made now put none there
    # (link_codes.py); older ones (`/?p=<token>`) do. Here rather than in `main()`, so that it holds however the
    # server was started, and after the web server has set up its logging.
    log_redaction.install()
    # Startup: registry is already initialized at module load. Apply
    # platform-DB migrations so the actors / invites / sessions tables
    # exist before any request hits an auth check.
    version = get_registry().migrate_platform()
    logger.info("Platform DB at schema version %d", version)
    get_registry().log_policy()
    # Apply any admin-persisted LLM settings (model / endpoint / key),
    # overriding the env-derived config the opponent booted with.
    _check_master_key()
    _check_public_url()
    _apply_persisted_llm_settings()
    _log_provider_libraries()
    _check_duckdb()
    _check_reply_decoding()
    _check_temperature()
    _check_llm_limits()
    _settle_prompt_override()
    # Close per-base connections nobody has used for a while, so memory
    # tracks the bases in use rather than every base ever opened
    # (policy in db/registry.py).
    sweeper = asyncio.create_task(_sweep_open_bases())
    # The daily backup (backup_schedule.py). The data directory is read
    # at each look: `--data-dir` reassigns it after this module loads.
    backup_mod.log_policy()
    backups = (
        asyncio.create_task(backup_schedule.loop(lambda: DATA_DIR))
        if backup_mod.policy().at is not None
        else None
    )
    yield
    for task in (sweeper, backups):
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    # Shutdown: close all open DuckDB connections to release locks and
    # flush WAL files. close_all is idempotent.
    get_registry().close_all()


async def _sweep_open_bases() -> None:
    """Run the registry's eviction sweep every `SWEEP_INTERVAL_SECONDS`
    for the life of the server. The sweep closes connections, so it
    runs in a worker thread rather than on the event loop."""
    while True:
        await asyncio.sleep(SWEEP_INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(get_registry().evict_idle)
        except Exception:
            logger.exception("Sweep of open bases failed")


app = FastAPI(title="Elenchus", version="0.1.0", lifespan=lifespan)
# The codes in links travel in a header, not in an address (link_codes.py).
app.add_middleware(link_codes.CodeFromHeader)


def _env_phase_b_enabled() -> bool:
    """Parse ELENCHUS_ENABLE_PHASE_B as a boolean. The default
    deployment must be Sloan-compliant (Phase B off), so anything
    other than an explicit truthy value resolves to False."""
    return os.environ.get("ELENCHUS_ENABLE_PHASE_B", "").lower() in ("1", "true", "yes", "on")


def _env_model() -> str:
    """`ELENCHUS_MODEL`, or the default when it is unset *or empty* — an
    `ELENCHUS_MODEL=` line in an env file must not send `model=""`."""
    return os.environ.get("ELENCHUS_MODEL") or DEFAULT_MODEL


opponent = Opponent(
    model=_env_model(),
    api_key=os.environ.get("ELENCHUS_API_KEY") or os.environ.get("ANTHROPIC_API_KEY"),
    base_url=os.environ.get("ELENCHUS_BASE_URL") or os.environ.get("ANTHROPIC_BASE_URL"),
    protocol=os.environ.get("ELENCHUS_PROTOCOL"),
    enable_phase_b=_env_phase_b_enabled(),
)


# ── Runtime LLM settings persistence ──
#
# Admins set the model / API endpoint / API key at runtime via the admin
# Settings modal (PUT /api/settings). Non-secret values live in plaintext
# in `platform_settings`; the API key is stored Fernet-encrypted (see
# secretbox) so it never lands in the DB file or backups in the clear.
# At startup we load and apply any persisted values; precedence is
# persisted > environment.

_S_MODEL = "llm_model"
_S_BASE_URL = "llm_base_url"
_S_PROTOCOL = "llm_protocol"
_S_API_KEY_ENC = "llm_api_key_enc"


def _persist_llm_settings(
    *,
    model: str | None = None,
    base_url: str | None = None,
    protocol: str | None = None,
    api_key: str | None = None,
) -> bool:
    """Persist non-secret LLM settings (plaintext) and the API key
    (encrypted). Returns whether the API key was persisted — False when a
    key was supplied but no master key (ELENCHUS_SECRET_KEY) is configured,
    in which case the key is live-only and won't survive a restart."""
    reg = get_registry()
    con = reg.platform_con()
    key_persisted = False
    with reg.platform_lock:
        if model:
            pdb.set_setting(con, _S_MODEL, model)
        if base_url is not None:  # "" explicitly clears back to the default endpoint
            pdb.set_setting(con, _S_BASE_URL, base_url)
        if protocol:
            pdb.set_setting(con, _S_PROTOCOL, protocol)
        if api_key:
            if secretbox.is_available():
                pdb.set_setting(con, _S_API_KEY_ENC, secretbox.encrypt(api_key))
                key_persisted = True
            else:
                logger.warning(
                    "API key set at runtime but NOT persisted: ELENCHUS_SECRET_KEY "
                    "is unset, so it cannot be stored encrypted and will be lost on restart."
                )
    return key_persisted


def _settle_prompt_override() -> None:
    """`ELENCHUS_PROMPT_DIR` is for development instances. An instance
    with a seeded study is a registered study's instance, whose prompt
    is frozen: the override is refused there, logged, and ignored for
    the life of the process. Either way the versions in force are
    logged, so the journal says what every turn will run under."""
    if prompts.override_active():
        try:
            seeded = pdb.studies_with_allocation_seed(get_registry().platform_con())
        except Exception:
            logger.exception("Could not check for seeded studies; refusing the prompt override")
            seeded = ["(unknown)"]
        if seeded:
            prompts.refuse_override(
                f"this instance carries a registered study ({', '.join(seeded)}); its prompts are frozen"
            )
    logger.info(
        "Answer format: %s sha256=%s (the opponent's answers, on the Anthropic protocol)",
        answer_format.VERSION,
        answer_format.sha256()[:12],
    )
    for family, info in prompts.versions().items():
        logger.info(
            "Prompt %s: %s sha256=%s%s",
            family,
            info["version"],
            info["sha256"][:12],
            f" (OVERRIDE from {prompts.override_dir()})" if info["overridden"] else "",
        )


def _installed_version(name: str) -> str | None:
    """The installed version of a distribution, or None when it is not
    installed."""
    import importlib.metadata

    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _provider_libraries() -> dict:
    """The versions of the provider libraries this process runs on. The
    release pins a range, not a version, and the Anthropic library
    decides which API version every request carries — so the journal,
    the System tab and each export say which one it was."""
    return {name: _installed_version(name) or "unknown" for name in ("anthropic", "openai")}


# The oldest `brotli` the provider libraries' HTTP layer can decode with.
BROTLI_MINIMUM = (1, 2)


def _reply_decoding_problem() -> str | None:
    """A sentence when the model's replies cannot be read on this
    machine, None otherwise.

    The provider libraries' HTTP layer (`httpx2`) uses the `brotli`
    package whenever one is installed, and needs 1.2.0 or later. With an
    older one it asks the provider for compressed replies and then
    cannot read them: every *successful* reply fails as "Connection
    error", while a refused key still comes through — so the fault looks
    like the network. Nothing in this project requires `brotli`; a stray
    old copy in the environment is the whole cause, and `pip` does not
    notice it. Found by the first real call on the 2.x library."""
    brotli = _installed_version("brotli")
    if brotli is None or _installed_version("httpx2") is None:
        return None
    try:
        version = tuple(int(part) for part in brotli.split(".")[:2])
    except ValueError:
        return None
    if version >= BROTLI_MINIMUM:
        return None
    return (
        f"The `brotli` package installed here ({brotli}) is too old for the provider "
        "libraries' HTTP layer, which needs 1.2.0 or later: replies from the model cannot "
        "be read and every call will fail as a connection error. On the server, upgrade it "
        "(`pip install 'brotli>=1.2.0'`) or remove it (`pip uninstall brotli`), then restart."
    )


def _check_reply_decoding() -> bool:
    """Say so, loudly, at startup when the model's replies cannot be
    read here (`_reply_decoding_problem`): an ERROR in the journal and an
    alert on the System tab, because the calls themselves will only say
    "connection error". Returns whether replies can be read."""
    problem = _reply_decoding_problem()
    if problem is None:
        return True
    logger.error("%s", problem)
    try:
        alerting_mod.dispatch(
            alerting_mod.Alert(
                severity=alerting_mod.Severity.CRITICAL,
                category="provider_library.brotli_too_old",
                subject="Replies from the model cannot be read on this server",
                body=problem,
            )
        )
    except Exception:
        logger.exception("Could not raise the provider_library.brotli_too_old alert")
    return False


def _log_provider_libraries() -> None:
    libs = _provider_libraries()
    logger.info("Provider libraries: anthropic %s, openai %s", libs["anthropic"], libs["openai"])


# The one major of DuckDB this release is made for. `pyproject.toml` says
# the same to the installer, and a test binds the two.
DUCKDB_MAJOR = 2


def _duckdb_version() -> str:
    """The DuckDB this process reads and writes every record with. The
    release allows one major (`pyproject.toml`), not one version, so the
    journal and the System tab say which it was; an export's manifest and
    a backup's already do."""
    return _installed_version("duckdb") or "unknown"


def _duckdb_problem() -> str | None:
    """A sentence when the DuckDB installed is not of the major this
    release is made for, None otherwise.

    The requirement keeps an installer from choosing another major, but
    not a person (`pip install -U duckdb` warns and goes ahead), and an
    upgrade made with `--no-deps` leaves the old one. It matters because
    of what was measured between 1.x and 2.0: a database file *created*
    under the newer major cannot be opened by the older one, while files
    that already existed stay readable by both — so every dialectic made
    under a newer DuckDB is one that going back would lose sight of, and
    the only way back is a restore from a backup."""
    version = _duckdb_version()
    major = version.split(".")[0]
    if major == str(DUCKDB_MAJOR):
        return None
    made_for = (
        f"DuckDB {version} is installed, and this release is made for DuckDB {DUCKDB_MAJOR}.x."
    )
    if major.isdigit() and int(major) < DUCKDB_MAJOR:
        return (
            f"{made_for} The older one is not what this release was tested on and is at or "
            "near the end of its support. The data opens under either; install the DuckDB the "
            f"release asks for (`pip install 'duckdb>={DUCKDB_MAJOR},<{DUCKDB_MAJOR + 1}'`) "
            'and restart. See "DuckDB" in the Operations Runbook.'
        )
    return (
        f"{made_for} A dialectic created under a newer DuckDB is stored in a form the older "
        "one cannot open, so every one made from now on makes going back harder. See "
        '"DuckDB" in the Operations Runbook before anything else is created.'
    )


def _check_duckdb() -> bool:
    """Log which DuckDB the process runs on and say so, loudly, when it
    is not of the major the release allows (`_duckdb_problem`): an ERROR
    in the journal and an alert on the System tab. The server carries on
    — the files are open already, and refusing would stop every session.
    Returns whether the DuckDB is the one the release is made for."""
    logger.info("DuckDB %s", _duckdb_version())
    problem = _duckdb_problem()
    if problem is None:
        return True
    logger.error("%s", problem)
    try:
        alerting_mod.dispatch(
            alerting_mod.Alert(
                severity=alerting_mod.Severity.CRITICAL,
                category="duckdb.major_not_supported",
                subject="The DuckDB installed is not the one this release is made for",
                body=problem,
            )
        )
    except Exception:
        logger.exception("Could not raise the duckdb.major_not_supported alert")
    return False


def _check_temperature() -> bool:
    """Log what the sampling temperature is, and say so, loudly, when
    `ELENCHUS_TEMPERATURE` asks for one that cannot be sent: Anthropic's
    API takes none (`llm_client.py`), so the value would be ignored
    without a word. The server keeps running on the provider's default.
    Called at startup and whenever the LLM settings change, since a
    change of protocol changes the answer. Returns whether the setting
    is in force (unset counts)."""
    problem = opponent.temperature_problem()
    if problem is None:
        logger.info("Sampling temperature: %s", opponent._temperature_note())
        return True
    logger.error("%s", problem)
    try:
        alerting_mod.dispatch(
            alerting_mod.Alert(
                severity=alerting_mod.Severity.HIGH,
                category="temperature.not_settable",
                subject="The configured sampling temperature is not in force",
                body=problem,
            )
        )
    except Exception:
        logger.exception("Could not raise the temperature.not_settable alert")
    return False


def _llm_limits() -> dict:
    """How long a model call may take here: the limits the client was
    built with, and what is wrong with the two settings if anything is."""
    client = getattr(opponent, "_llm_client", None)
    configured = configured_limits()
    return {
        "request_seconds": getattr(client, "request_timeout_s", configured["request_seconds"]),
        "call_seconds": getattr(client, "max_call_s", configured["call_seconds"]),
        "problems": configured["problems"],
    }


def _check_llm_limits() -> bool:
    """Log how long a model call may take, and say so, loudly, when
    `ELENCHUS_LLM_REQUEST_SECONDS` or `ELENCHUS_LLM_CALL_SECONDS` is set
    to something that is not a number of seconds: the value is not used
    and the default is, which may be longer than the reverse proxy waits
    — the very thing the setting was for. Returns whether both settings
    are usable (unset counts)."""
    limits = _llm_limits()
    logger.info(
        "Model calls: one request at most %.0f s, a whole call (retries and waits "
        "included) at most %.0f s",
        limits["request_seconds"],
        limits["call_seconds"],
    )
    if not limits["problems"]:
        return True
    for problem in limits["problems"]:
        logger.error("%s", problem)
    try:
        alerting_mod.dispatch(
            alerting_mod.Alert(
                severity=alerting_mod.Severity.HIGH,
                category="llm_limits.invalid",
                subject="A limit on model calls is set to something that is not a number",
                body=" ".join(limits["problems"]),
            )
        )
    except Exception:
        logger.exception("Could not raise the llm_limits.invalid alert")
    return False


def _check_public_url() -> bool:
    """Log where the links the server writes into mail will point, and
    say so, loudly, when `ELENCHUS_PUBLIC_URL` is set to something that
    cannot be the start of a link (`public_url.py`). The server keeps
    running on the request's own address — but a wrong link in an
    invitation is found by the person who cannot sign in, so the journal
    gets an ERROR and the System tab an alert. Returns whether the
    setting is usable (unset counts)."""
    state = public_url.status()
    if state["problem"] is None:
        if state["configured"]:
            logger.info("Links in mail begin with %s (%s)", state["configured"], public_url.ENV)
        else:
            logger.info(
                "Links in mail begin with the address each request arrives at (%s is not set)",
                public_url.ENV,
            )
        return True
    logger.error(
        "%s Links in mail use the address each request arrives at instead.", state["problem"]
    )
    try:
        alerting_mod.dispatch(
            alerting_mod.Alert(
                severity=alerting_mod.Severity.HIGH,
                category="public_url.invalid",
                subject="The address for links in mail is not usable",
                body=(
                    f"{state['problem']} Until it is corrected on the server, links in "
                    "invitations, login links and password resets begin with the address "
                    "each request arrives at, which may not be the address people use."
                ),
            )
        )
    except Exception:
        logger.exception("Could not raise the public_url.invalid alert")
    return False


def _check_master_key() -> bool:
    """Say so, loudly, when `ELENCHUS_SECRET_KEY` is the text of a command
    (`$(openssl …)` pasted into an env file) instead of a generated key.
    The server keeps running — refusing the key would lose the stored LLM
    key and stop every session — but the journal gets an ERROR and the
    System tab an alert, because nothing else would ever show it. Returns
    whether the key passed."""
    problem = secretbox.key_problem()
    if problem is None:
        return True
    logger.error("%s", problem)
    try:
        alerting_mod.dispatch(
            alerting_mod.Alert(
                severity=alerting_mod.Severity.HIGH,
                category="secret_key.unexpanded",
                subject="The server's master key is not secret",
                body=problem,
            )
        )
    except Exception:
        logger.exception("Could not raise the secret_key.unexpanded alert")
    return False


def _apply_persisted_llm_settings() -> None:
    """Load persisted LLM settings and reconfigure the opponent. Called at
    startup after platform migrations. Persisted values override the
    environment-derived configuration the opponent booted with."""
    con = get_registry().platform_con()
    model = pdb.get_setting(con, _S_MODEL)
    base_url = pdb.get_setting(con, _S_BASE_URL)
    protocol = pdb.get_setting(con, _S_PROTOCOL)
    enc = pdb.get_setting(con, _S_API_KEY_ENC)
    api_key = secretbox.decrypt(enc) if enc else None
    if enc and api_key is None:
        logger.warning(
            "A persisted API key exists but could not be decrypted "
            "(ELENCHUS_SECRET_KEY is unset or has changed); leaving it unset."
        )
    if any(v is not None for v in (model, base_url, protocol, api_key)):
        opponent.reconfigure(model=model, api_key=api_key, base_url=base_url, protocol=protocol)
        logger.info(
            "Applied persisted LLM settings: model=%s, base_url=%s, api_key=%s",
            model,
            base_url or "(default)",
            "set" if api_key else "unchanged",
        )


def _get_state(name: str) -> DialecticalState:
    """Return the cached DialecticalState for `name`, translating
    registry exceptions into HTTP responses. Thin wrapper over the
    DBRegistry that keeps route handlers ignorant of registry internals.

    This function performs *no* authorization check. Use
    `_authorize_and_get_state` for protected routes.
    """
    try:
        return get_registry().get(name)
    except FileNotFoundError as e:
        raise HTTPException(404, f"Dialectic '{name}' not found") from e
    except ValueError as e:
        logger.error("Corrupt dialectic file for '%s': %s", name, e)
        raise HTTPException(422, f"Dialectic '{name}' has a corrupt database file") from e


def _authorize_base_access(name: str, actor: dict) -> None:
    """Verify the current actor **owns** the named dialectic — the only
    authorization there is on the working routes.

    There is no staff bypass: an admin is refused exactly like any other
    non-owner. Reading someone else's dialectic is a separate, explicit
    act (read-only, with a stated reason, logged — docs/data-access.md);
    it never happens through the owner's routes, which can also write and
    delete. Non-owners and missing bases both get 404 — saying that a
    name exists but belongs to someone else is a leak. A legacy flat file
    with no `bases` row has no owner, so nobody reaches it until
    `elenchus migrate-legacy` registers it.
    """
    base = pdb.find_base(get_registry().platform_con(), name)
    if base is None or base["owner_id"] != actor["id"]:
        if base is not None:
            logger.info(
                "Refused: actor %s (%s) is not the owner of dialectic %r",
                actor.get("id"),
                actor.get("kind"),
                name,
            )
        raise HTTPException(404, f"Dialectic '{name}' not found")


def _authorize_and_get_state(name: str, actor: dict) -> DialecticalState:
    """Combine authorization and state lookup for protected routes."""
    _authorize_base_access(name, actor)
    return _get_state(name)


def _resolve_session_base(session_id: int, actor: dict) -> str:
    """Resolve a session id to the base name it addresses, for the
    session-keyed API. Returns the base name (the internal storage key).

    Missing sessions and sessions owned by another actor BOTH return 404
    — the same name-existence leak-prevention posture as base access;
    an admin is a non-owner like any other. Sessions without a bound base (e.g. a study
    session still in briefing) are treated as not-found for this API,
    which only addresses working dialectic sessions.
    """
    sess = pdb.find_session(get_registry().platform_con(), session_id)
    if sess is None or sess.get("base_id") is None:
        raise HTTPException(404, f"Session {session_id} not found")
    if sess["actor_id"] != actor["id"]:
        raise HTTPException(404, f"Session {session_id} not found")
    return sess["base_id"]


# ── LLM failure → HTTP response mapping ──────────────────────────────
#
# When an LLM call fails after retries, the Opponent raises LLMCallError
# carrying a classified ChatResult. The two helpers below translate the
# category into (a) an HTTP status that downstream tools (probes, error
# trackers) can group on, and (b) a user-facing string the frontend
# shows verbatim. The frontend doesn't need to know which categories
# exist — it just renders `detail.user_message`.

_HTTP_STATUS_BY_CATEGORY: dict[ChatCategory, int] = {
    ChatCategory.AUTH_FAILURE: 503,  # platform issue, not the user's fault
    ChatCategory.RATE_LIMIT: 503,
    ChatCategory.PROVIDER_ERROR: 503,
    ChatCategory.TIMEOUT: 504,
    ChatCategory.NETWORK_ERROR: 503,
    ChatCategory.CONTENT_POLICY: 422,  # the request itself was refused
    ChatCategory.TOKEN_OVERFLOW: 413,  # payload too large
    ChatCategory.BAD_REQUEST: 400,
    ChatCategory.UNKNOWN: 500,
}

_USER_MESSAGE_BY_CATEGORY: dict[ChatCategory, str] = {
    ChatCategory.AUTH_FAILURE: (
        "The AI service can't be reached right now. The administrator has been notified."
    ),
    ChatCategory.RATE_LIMIT: (
        "The AI service is busy. Pausing for a moment — please try "
        "your message again in a few seconds."
    ),
    ChatCategory.PROVIDER_ERROR: (
        "The AI service is temporarily unavailable. Please try again shortly."
    ),
    ChatCategory.TIMEOUT: (
        "The AI took too long to respond. Try a shorter message, or try again."
    ),
    ChatCategory.NETWORK_ERROR: (
        "Couldn't reach the AI service over the network. Please try again."
    ),
    ChatCategory.CONTENT_POLICY: ("The AI declined to respond to this message. Try rephrasing."),
    ChatCategory.TOKEN_OVERFLOW: (
        "This conversation has grown too long for the AI to read in "
        "one go. Consider starting a fresh dialectic on the same topic."
    ),
    ChatCategory.BAD_REQUEST: (
        "Something was wrong with the request. Please contact your "
        "administrator if this keeps happening."
    ),
    ChatCategory.UNKNOWN: (
        "An unexpected error occurred. Please try again, or contact "
        "your administrator if it persists."
    ),
}


def _http_status_for_chat_category(category: ChatCategory) -> int:
    return _HTTP_STATUS_BY_CATEGORY.get(category, 500)


def _user_message_for_chat_category(category: ChatCategory) -> str:
    return _USER_MESSAGE_BY_CATEGORY.get(
        category,
        "Something went wrong. Please try again.",
    )


def _about_how_long(seconds: float) -> str:
    """A wait as a person would say it: "about 20 seconds", "about 2
    minutes" — rounded up, never down, so it is not too early when over."""
    if seconds < 90:
        n = max(5, int(-(-seconds // 5) * 5))
        return f"about {n} seconds"
    return f"about {int(-(-seconds // 60))} minutes"


def _user_message_for_chat_result(result) -> str:
    """The sentence shown for a failed model call: the category's own —
    and, when the provider said how long to wait before another request
    (`ChatResult.retry_after_s`), that length in place of "a few
    seconds". The call was ended without waiting that long (a call waits
    30 s in all at most), so the person is told instead."""
    asked = getattr(result, "retry_after_s", None)
    if asked and result.category in (ChatCategory.RATE_LIMIT, ChatCategory.PROVIDER_ERROR):
        return (
            f"The AI service is busy. Please send your message again in {_about_how_long(asked)}."
        )
    return _user_message_for_chat_category(result.category)


def _is_baseline_for_actor_and_base(actor_id: int, base_id: str) -> bool:
    """Whether `actor_id` has a live participant session in the
    `baseline` condition whose `base_id` matches the request's base.

    Used by the message route to choose between the dialectic
    opponent (Elenchus condition) and the free-form chat path
    (baseline). Returns False for any actor without a live session,
    or with a session bound to a different base — i.e. the default
    is always the dialectic path.
    """
    try:
        session = pdb.find_live_session_for_actor(get_registry().platform_con(), actor_id)
    except Exception:
        # Don't crash the message route on a routing-lookup failure;
        # fall back to dialectic mode (the safe default for any
        # actor who isn't a Sloan participant).
        logger.exception("Baseline-routing lookup failed; defaulting to dialectic")
        return False
    if session is None:
        return False
    if session.get("condition") != "baseline":
        return False
    # The attached task base — and, by naming convention, the tutorial
    # practice base — both run in the participant's condition. The
    # practice base is never attached to the session (only the task
    # base is, for export/analysis), so it's matched by name.
    if session.get("base_id") == base_id:
        return True
    return base_id == f"practice-{session['id']}"


# ── API Models ──


class CreateRequest(BaseModel):
    name: str
    topic: str | None = None


class MessageRequest(BaseModel):
    message: str
    context: dict | None = None


class TensionAction(BaseModel):
    action: str  # 'accept' or 'contest'


class RetractRequest(BaseModel):
    proposition: str


class DeriveRequest(BaseModel):
    gamma: list[str]
    delta: list[str]


class SettingsUpdate(BaseModel):
    api_key: str | None = None
    base_url: str | None = None
    model: str | None = None
    protocol: str | None = None


# ─── Auth request models ──────────────────────────────────────────────


class LoginRequest(BaseModel):
    email: str
    password: str


class SignupRequest(BaseModel):
    token: str
    display_name: str
    password: str
    email_override: str | None = None
    # The notice (notice.py) must be accepted to open an account; the
    # research-use choice defaults to no (docs/data-access.md).
    accept_terms: bool = False
    research_use: bool = False


class ResearchUseRequest(BaseModel):
    research_use: bool


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


class MagicLinkRequest(BaseModel):
    email: str


class ForgotPasswordRequest(BaseModel):
    email: str


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


class SetPasswordRequest(BaseModel):
    new_password: str


class InviteCreateRequest(BaseModel):
    # A misspelt field (`email` for `intended_email`) used to be dropped
    # without a word, issuing an invite with no address; refuse it instead.
    model_config = ConfigDict(extra="forbid")

    role: str
    intended_email: str | None = None
    ttl_days: int | None = 30


class ParticipantTokenRequest(BaseModel):
    """Body for `POST /api/admin/study/tokens`. Researchers issue one
    of these per (participant, condition) — within-subjects design
    means the same participant gets two tokens (elenchus + baseline)."""

    study_id: str
    condition: str  # 'elenchus' | 'baseline'
    display_name: str  # researcher's label for this participant
    scheduled_start: str | None = None  # ISO timestamp
    scheduled_end: str | None = None
    notes: str | None = ""
    # The writing task for this session: a short title (also names the
    # task base, so the opponent sees it as the dialectic's topic) and
    # the longer framing shown in the writing pane.
    topic_title: str | None = ""
    topic_brief: str | None = ""


class TextAssignmentRequest(BaseModel):
    """Body for `POST /api/admin/study/{study_id}/text-assignments`.
    Omit `participant_ids` to assign every participant of the study
    with both texts submitted that the judge doesn't already have."""

    judge_actor_id: int
    participant_ids: list[int] | None = None


class PairRatingRequest(BaseModel):
    """Body for `POST /api/judge/pairs/{pair_id}/rate`: one of the
    pair's two texts, by its label, rated on every dimension with a
    one-sentence justification per dimension."""

    label: str  # 'A' | 'B'
    ratings: dict  # dimension key → integer score; see text_judging.py
    justifications: dict  # dimension key → one sentence
    seconds_spent: int | None = None  # how long the form was open


class PairRankingRequest(BaseModel):
    """Body for `POST /api/judge/pairs/{pair_id}/rank`."""

    preferred: str  # 'A' | 'B'
    seconds_spent: int | None = None


class ConditionGuessRequest(BaseModel):
    """Body for `POST /api/judge/guesses`: a guess at one text's
    condition, identified as the judge knows it — by pair and label."""

    pair_id: int
    label: str  # 'A' | 'B'
    guess: str  # 'elenchus' | 'baseline' | 'unsure'
    confidence: int | None = None  # 1–7


class StudyConfigRequest(BaseModel):
    """Body for `PUT /api/admin/study/{study_id}/config`: the study's
    two topics and the minimum gap between a participant's sessions."""

    topic_a_title: str
    topic_a_brief: str = ""
    topic_b_title: str
    topic_b_brief: str = ""
    min_gap_hours: int = 48
    # How long this study's main task is meant to take (the writing
    # pane's clock and its hard stop). None = the server's default.
    task_minutes: int | None = None
    # The longest a participant's two sessions may be apart. Not a gate:
    # a pair outside it is flagged for the sensitivity analysis. 0 = none.
    max_gap_days: int | None = 21
    # A development study: run by the team on itself to tune the system.
    # Its sessions' records may be opened in the Dialectics tab. Can't
    # carry an allocation seed, and can't change once anyone is enrolled.
    development: bool = False


class EnrolParticipantRequest(BaseModel):
    """Body for `POST /api/admin/study/{study_id}/participants`.

    Leave the allocation fields unset to draw the participant's cell by
    permuted-block randomization. Set **both** to place them by hand —
    for a replacement who should take the cell of the person replaced."""

    display_name: str
    first_condition: str | None = None  # 'elenchus' | 'baseline'
    first_topic: str | None = None  # 'A' | 'B'
    notes: str | None = ""
    # Screening covariates (Registered Report §2.2): coded levels from
    # `pdb.SCREENING_LEVELS`, '' = not recorded.
    ontology_experience: str = ""
    prior_llm_use: str = ""
    nominated_topic: bool = False


class StudyTextRequest(BaseModel):
    """Body for `PUT /api/study/session/text` (autosave) and
    `POST /api/study/session/finish` (submit)."""

    content: str
    trigger: str = "autosave"  # 'autosave' | 'blur' | 'paste'


class EditorEventsRequest(BaseModel):
    """Body for `POST /api/study/session/text/events`. Each event is
    `{type, ...}`; see `study_text.EDITOR_EVENT_PAYLOAD_KEYS` for the
    types and the payload keys kept."""

    events: list[dict]


# ── API Routes ──

# ─── Auth ─────────────────────────────────────────────────────────────


def _set_session_cookie(response: Response, token: str) -> None:
    """Attach the session cookie to a response. HTTP-only + SameSite=Lax
    is the safe default; secure=True is enabled via the SESSION_COOKIE_SECURE
    env var (set in production behind HTTPS)."""
    secure = os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
    response.set_cookie(
        key=auth.SESSION_COOKIE,
        value=token,
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=int(auth.SESSION_TTL.total_seconds()),
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=auth.SESSION_COOKIE, samesite="lax")


@app.post("/api/auth/login")
def login(req: LoginRequest, response: Response):
    """Verify credentials and set a session cookie."""
    actor = auth.authenticate(req.email, req.password)
    if actor is None:
        raise HTTPException(401, "Invalid email or password")
    token = auth.create_session(actor["id"], method="password")
    _set_session_cookie(response, token)
    return {"actor_id": actor["id"], "display_name": actor["display_name"], "kind": actor["kind"]}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    """Revoke the current session and clear its cookie. Idempotent —
    succeeds even if no cookie is present."""
    token = request.cookies.get(auth.SESSION_COOKIE)
    if token:
        auth.revoke_session(token)
    _clear_session_cookie(response)
    return {"status": "logged_out"}


@app.get("/api/auth/invites/{token}")
def peek_invite(token: str):
    """What the sign-up page needs to know about an invitation before
    the person fills it in: the role it grants, and the email it was
    made for, which the page shows because it is what they will sign in
    with (a password manager otherwise saved the display name). An
    invite issued without one is only usable if the form asks for it — it
    used not to, which made every such invite a dead end. Holding the token is the authorization; an unknown, used
    or expired token is a 404 and says nothing more."""
    invite = pdb.find_invite(get_registry().platform_con(), token)
    if invite is None or invite.get("consumed_at") is not None:
        raise HTTPException(404, "This invitation isn't valid (it may have been used already).")
    expires = invite.get("expires_at")
    if expires is not None:
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        if expires < datetime.now(UTC):
            raise HTTPException(404, "This invitation has expired — ask for a new one.")
    email = invite.get("intended_email") or None
    return {"role": invite["role"], "needs_email": not email, "email": email}


@app.post("/api/auth/signup")
def signup(req: SignupRequest, response: Response):
    """Consume an invite, create the actor it authorizes, and start a
    session in one atomic step."""
    if not req.accept_terms:
        raise HTTPException(
            422,
            {
                "user_message": "To open an account you need to have read the notice about "
                "what is recorded and who can see it."
            },
        )
    result = invites.signup_with_invite(
        token=req.token,
        display_name=req.display_name,
        password=req.password,
        email_override=req.email_override,
        notice_version=notice.NOTICE_VERSION,
        research_use=req.research_use,
    )
    _set_session_cookie(response, result["session_token"])
    return {"actor_id": result["actor_id"], "role": result["role"]}


@app.post("/api/auth/change-password")
def change_password(
    req: ChangePasswordRequest,
    response: Response,
    actor: dict = Depends(auth.current_actor),
):
    """Change the current actor's password. All outstanding sessions
    (including this one) are revoked; this route issues a fresh session
    to keep the user logged in."""
    ok = auth.change_password(actor["id"], req.old_password, req.new_password)
    if not ok:
        raise HTTPException(400, "Old password did not verify")
    # Re-issue a session token since change_password revoked all of them.
    token = auth.create_session(actor["id"], method="password_change")
    _set_session_cookie(response, token)
    return {"status": "changed"}


@app.post("/api/auth/magic-link")
def request_magic_link(req: MagicLinkRequest, request: Request):
    """Email a login link — **only to an active, registered account**,
    rate-limited (`auth.magic_link_recipient`). The response is the same
    whether or not anything was sent, so it doesn't reveal which
    addresses are registered; but this form is public, and it must not
    be a way to make the server email strangers."""
    actor = auth.magic_link_recipient(req.email)
    if actor is not None:
        base_url = public_url.base_url(request)
        token = auth.issue_magic_link(actor["email"])
        try:
            from . import email_service

            email_service.send_magic_link_email(
                token=token, recipient=actor["email"], base_url=base_url
            )
        except Exception:
            logger.exception("Failed to send magic-link email")
    else:
        logger.info("Login link requested for an address with no active account; nothing sent")
    return {"status": "sent"}


@app.get("/api/auth/magic/{token}")
def consume_magic_link(token: str, response: Response):
    """Consume a magic-link token. If valid, issues an auth session for
    the actor identified by the link's email and returns 200; if the
    actor doesn't exist, returns 404."""
    email = auth.consume_magic_link(token)
    if email is None:
        raise HTTPException(400, "Invalid or expired magic link")
    con = get_registry().platform_con()
    actor = pdb.find_actor_by_email(con, email)
    if actor is None:
        raise HTTPException(404, f"No account exists for {email}")
    session_token = auth.create_session(actor["id"], method="magic_link")
    _set_session_cookie(response, session_token)
    return {"actor_id": actor["id"], "display_name": actor["display_name"], "kind": actor["kind"]}


@app.get("/api/auth/me")
def me(actor: dict = Depends(auth.current_actor)):
    """Return the current actor's public fields."""
    return {
        "id": actor["id"],
        "kind": actor["kind"],
        "email": actor["email"],
        "display_name": actor["display_name"],
        "must_change_password": bool(actor.get("must_change_password")),
        # The notice and the research-use choice (docs/data-access.md).
        # A participant is not an account holder: the gate never shows.
        "terms_version": actor.get("terms_version"),
        "terms_current": actor["kind"] == "participant"
        or notice.is_current(actor.get("terms_version")),
        "research_use": bool(actor.get("research_use")),
    }


@app.get("/api/notice")
def get_notice():
    """The notice every account holder accepts — public, so the sign-up
    form can show it before there is an account."""
    return notice.payload()


@app.post("/api/auth/accept-terms")
def accept_terms(req: ResearchUseRequest, actor: dict = Depends(auth.current_actor)):
    """An existing account accepts the current notice (first sign-in
    after the notice arrived, or after a rewording) and makes the
    research-use choice in the same breath."""
    if actor["kind"] == "participant":
        raise HTTPException(400, "Study participants are not asked to accept the notice.")
    reg = get_registry()
    with reg.platform_lock:
        con = reg.platform_con()
        pdb.record_terms_acceptance(con, actor["id"], notice.NOTICE_VERSION)
        pdb.set_research_use(con, actor["id"], req.research_use, notice.NOTICE_VERSION)
    logger.info(
        "Notice v%s accepted by actor %s (research_use=%s)",
        notice.NOTICE_VERSION,
        actor["id"],
        req.research_use,
    )
    return {"terms_version": notice.NOTICE_VERSION, "research_use": req.research_use}


@app.put("/api/auth/research-use")
def set_research_use_route(req: ResearchUseRequest, actor: dict = Depends(auth.current_actor)):
    """Turn the research-use choice on or off. Either way is recorded;
    from 'off' on, nothing of the person's goes into a research export."""
    if actor["kind"] == "participant":
        raise HTTPException(400, "Study participants have no research-use choice to make here.")
    reg = get_registry()
    with reg.platform_lock:
        pdb.set_research_use(
            reg.platform_con(), actor["id"], req.research_use, notice.NOTICE_VERSION
        )
    logger.info("Research use set to %s by actor %s", req.research_use, actor["id"])
    return {"research_use": req.research_use}


@app.post("/api/auth/forgot-password")
def forgot_password(req: ForgotPasswordRequest, request: Request):
    """Self-service reset request. Always returns 200 with the same body
    (no email enumeration). If the email belongs to an active,
    password-holding account and isn't rate-limited, issue a reset token
    and email the link (console backend just logs it). Does NOT revoke any
    sessions — otherwise anyone could log a user out by typing their email."""
    from . import email_service

    con = get_registry().platform_con()
    actor = pdb.find_actor_by_email(con, req.email) if req.email else None
    if (
        actor
        and actor.get("deactivated_at") is None
        and actor.get("password_hash")
        and not auth.reset_rate_limited(actor["id"])
    ):
        ip = request.client.host if request.client else None
        token = auth.issue_password_reset(actor["id"], request_ip=ip)
        base_url = public_url.base_url(request)
        try:
            email_service.send_password_reset_email(token, actor["email"], base_url)
        except Exception:
            logger.exception("Failed to send password-reset email")
    return {"status": "ok"}


@app.post("/api/auth/reset-password")
def reset_password(req: ResetPasswordRequest):
    """Consume a reset token and set a new password. Revokes all of the
    actor's sessions (no session issued here — they sign in fresh)."""
    complaint = auth.password_complaint(req.new_password)
    if complaint:
        raise HTTPException(400, complaint)
    actor = auth.consume_password_reset(req.token, req.new_password)
    if actor is None:
        raise HTTPException(400, "This reset link is invalid or has expired.")
    if actor.get("email"):
        from . import email_service

        try:
            email_service.send_password_changed_notification(actor["email"])
        except Exception:
            logger.exception("Failed to send password-changed notification")
    return {"status": "ok"}


@app.post("/api/auth/set-password")
def set_password(
    req: SetPasswordRequest, response: Response, actor: dict = Depends(auth.current_actor)
):
    """Set a new password during a forced change (must_change_password).
    Only valid when the flag is set — normal changes use change-password
    with the old password. Re-issues the current session afterward."""
    if not actor.get("must_change_password"):
        raise HTTPException(403, "No password change is required for this account.")
    complaint = auth.password_complaint(req.new_password)
    if complaint:
        raise HTTPException(400, complaint)
    auth.force_set_password(actor["id"], req.new_password)
    token = auth.create_session(actor["id"], method="password_change")
    _set_session_cookie(response, token)
    if actor.get("email"):
        from . import email_service

        try:
            email_service.send_password_changed_notification(actor["email"])
        except Exception:
            logger.exception("Failed to send password-changed notification")
    return {"status": "ok"}


# ─── Admin: invites ───────────────────────────────────────────────────


@app.post("/api/admin/invites")
def admin_create_invite(
    req: InviteCreateRequest,
    request: Request,
    actor: dict = Depends(auth.require_admin),
):
    """Issue an invite. If `intended_email` is set, the EmailService
    delivers the invite link automatically (or logs it via the console
    backend)."""
    from datetime import timedelta

    base_url = public_url.base_url(request)
    ttl = timedelta(days=req.ttl_days) if req.ttl_days else None
    issued = invites.issue_invite_with_outcome(
        role=req.role,
        issued_by=actor["id"],
        intended_email=req.intended_email,
        ttl=ttl,
        base_url=base_url,
    )
    return {
        "token": issued["token"],
        "role": req.role,
        "intended_email": req.intended_email,
        # True = emailed; False = the email FAILED (pass the link on by
        # hand); None = nothing to email, or no mail backend.
        "emailed": issued["emailed"],
    }


@app.get("/api/admin/invites")
def admin_list_invites(actor: dict = Depends(auth.require_admin)):
    """List all invites issued by this platform."""
    return {"invites": invites.list_invites()}


@app.delete("/api/admin/invites/{token}")
def admin_revoke_invite(token: str, actor: dict = Depends(auth.require_admin)):
    """Revoke an unconsumed invite."""
    if not invites.revoke_invite(token):
        raise HTTPException(404, "Invite not found or already consumed")
    return {"status": "revoked", "token": token}


class BackupRequest(BaseModel):
    """Body for POST /api/admin/backup. Both fields optional; defaults
    are: dump every base + platform into `{DATA_DIR}/backups/`, and
    apply the retention rule (`ELENCHUS_BACKUP_RETENTION_DAYS`)."""

    output_dir: str | None = None
    keep: int | None = None  # retention by count instead: keep this many newest


@app.post("/api/admin/backup")
async def admin_run_backup(req: BackupRequest, actor: dict = Depends(auth.require_admin)):
    """Run a backup now: the same pipeline the daily schedule runs
    (`backup.run`) — snapshot, encrypt if there is a key, delete what is
    too old, copy off the machine if a place is configured, record the
    run. 409 while another backup is running; 500 with a `user_message`
    if this one failed (the failure is recorded and alerted either
    way)."""
    try:
        result = await backup_mod.run(
            DATA_DIR,
            run_kind="manual",
            actor_id=actor["id"],
            output_dir=req.output_dir,
            keep=req.keep,
        )
    except backup_mod.BackupBusy:
        raise HTTPException(
            409,
            detail={
                "error": "backup_running",
                "user_message": "A backup is already running. Try again in a minute.",
            },
        ) from None
    if result["outcome"] == "failed":
        raise HTTPException(
            500,
            detail={
                "error": "backup_failed",
                "user_message": f"The backup failed: {result['error']}",
            },
        )
    return {
        "archive": result["archive"],
        "timestamp": result["timestamp"],
        "bases_dumped": result["bases_dumped"],
        "bases_failed": result["bases_failed"],
        "pruned": result["pruned"],
        "encrypted": result["encrypted"],
        "copy": result["copy"],
        "outcome": result["outcome"],
    }


@app.get("/api/admin/backup")
def admin_list_backups(actor: dict = Depends(auth.require_admin)):
    """List every backup archive currently on disk, newest first."""
    output_dir = os.path.join(DATA_DIR, "backups")
    return {"backups": backup_mod.list_backups(output_dir), "output_dir": output_dir}


@app.get("/api/admin/integrity")
def admin_integrity_summary(actor: dict = Depends(auth.require_admin)):
    """One row per registered base: total calls, cost, tokens. Sorted
    by cost descending. Cheap (usage-table-only); doesn't open any
    per-base files."""
    return {"bases": integrity_mod.list_base_integrity_summaries()}


@app.get("/api/admin/integrity/{base_id}")
def admin_integrity_detail(
    base_id: str,
    actor: dict = Depends(auth.require_admin),
):
    """Full integrity report for one base. Joins usage-table stats
    (calls by category, p50/p95 latency, mean attempts, total cost)
    with per-base content metrics (|C|, |D|, tensions by status,
    implications, conversation turns)."""
    return integrity_mod.compute_base_integrity(base_id)


@app.get("/api/admin/usage")
def admin_usage(
    days: int = 30,
    actor: dict = Depends(auth.require_admin),
):
    """Cost / token rollup for the admin dashboard.

    Returns the total over the requested window, per-day buckets for
    plotting, and a per-actor breakdown so the admin can see who's
    driving usage. `days` defaults to 30 — Phase C's budget alerts
    (next commit) will hook into the same data."""
    reg = get_registry()
    con = reg.platform_con()
    return {
        "window_days": days,
        "total": pdb.total_cost(con),
        "by_day": pdb.daily_cost(con, days=days),
        "by_actor": pdb.cost_by_actor(con),
    }


class CostBudgetRequest(BaseModel):
    """The budget lines the cost dashboard reports against — LLM,
    infrastructure, or both, over one period. All fields None clears it."""

    llm_usd: float | None = None
    infra_usd: float | None = None
    period_start: str | None = None
    period_end: str | None = None
    label: str | None = None


@app.get("/api/admin/costs")
def admin_costs(
    days: int = 30,
    actor: dict = Depends(auth.require_admin),
):
    """The cost dashboard: LLM spend priced **at read time** from the
    recorded token counts (`costs.py`), so a corrected price table
    corrects the history too and an unpriced model is reported as
    unpriced rather than as $0. `days` is the window for the by-day /
    by-model / by-purpose / by-actor / waste views (0 = all time);
    totals, the study rollup and the budget line ignore it."""
    if days < 0 or days > 3660:
        raise HTTPException(422, "days must be between 0 and 3660")
    reg = get_registry()
    with reg.platform_lock:
        return costs_mod.build_report(reg.platform_con(), days=days)


@app.put("/api/admin/costs/budget")
def admin_set_cost_budget(
    req: CostBudgetRequest,
    actor: dict = Depends(auth.require_admin),
):
    """Set (or clear) the LLM budget line shown on the cost dashboard.
    Display only — nothing is cut off when it is exceeded."""
    reg = get_registry()
    clearing = (
        req.llm_usd is None
        and req.infra_usd is None
        and not req.period_start
        and not req.period_end
    )
    with reg.platform_lock:
        try:
            budget = costs_mod.set_budget(
                reg.platform_con(), None if clearing else req.model_dump()
            )
        except ValueError as e:
            raise HTTPException(422, detail={"user_message": str(e)}) from None
    logger.info(
        "Cost budget %s by actor=%s: %s", "cleared" if clearing else "set", actor["id"], budget
    )
    return {"budget": budget}


# ── System (admin dashboard) ──
#
# What an admin needs to keep the platform healthy, without a shell:
# is it up and on which release, can it reach the LLM, can it send mail,
# what has it been alerting about, when was it last backed up.

_SERVER_STARTED_AT = datetime.now(UTC)


@app.get("/api/admin/system")
def admin_system(request: Request, actor: dict = Depends(auth.require_admin)):
    """One read for the System tab: release and schema, LLM and email
    configuration (never a secret), where the server listens and where
    its mailed links point, disk space, backups, and the newest alerts."""
    import shutil

    reg = get_registry()
    con = reg.platform_con()
    row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    backups_dir = os.path.join(DATA_DIR, "backups")
    backups = []
    for path in backup_mod.list_backups(backups_dir)[:10]:
        with contextlib.suppress(OSError):
            stat = os.stat(path)
            backups.append(
                {
                    "name": os.path.basename(path),
                    "size_bytes": stat.st_size,
                    "modified_utc": datetime.fromtimestamp(stat.st_mtime, UTC).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    ),
                }
            )
    disk = shutil.disk_usage(DATA_DIR)
    alerts = alerting_mod.list_alerts(con, limit=50)
    day_ago = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    return {
        "version": elenchus_version,
        "schema_version": int(row[0]) if row and row[0] else None,
        "started_utc": _SERVER_STARTED_AT.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "server_timezone": time.tzname[0],
        "network": _network_payload(request),
        "llm": _settings_payload(),
        "sampling": {
            "temperature_sent": opponent.temperature,
            "temperature_configured": opponent.configured_temperature,
            "problem": opponent.temperature_problem(),
        },
        "libraries": _provider_libraries(),
        "llm_limits": _llm_limits(),
        "duckdb": {"version": _duckdb_version(), "problem": _duckdb_problem()},
        "prompts": {
            "versions": prompts.versions(),
            "override_active": prompts.override_active(),
            # The shape the opponent's answers are held to (structured
            # outputs): label and hash, as the export manifest carries it.
            "answer_format": answer_format.identity(),
        },
        "email": {
            "backend": email_service_mod.active_backend(),
            "enabled": email_service_mod.active_backend() == "smtp",
            "alert_email_to": bool(os.environ.get("ALERT_EMAIL_TO", "").strip()),
            # The most recent send since the server started — being
            # configured to send mail is not the same as mail arriving.
            "last_delivery": email_service_mod.delivery_status(),
        },
        "disk": {"free_bytes": disk.free, "total_bytes": disk.total},
        "backups": backups,
        "backups_total": len(backup_mod.list_backups(backups_dir)),
        "backup": backup_mod.status(
            DATA_DIR, con, up_since=_SERVER_STARTED_AT.replace(tzinfo=None)
        ),
        "alerts": alerts,
        "alerts_last_24h": sum(1 for a in alerts if a["at_utc"] >= day_ago),
        "phase_b_enabled": opponent.enable_phase_b,
    }


def _network_payload(request: Request) -> dict:
    """Where the server listens and where the links it writes into mail
    point, for the System tab. `mail_links_base` is what a mailed link
    would begin with if this very request sent one — the page compares
    it with the address in the admin's own browser, which is the address
    that works. `listen` is None when the server was not started by
    `elenchus serve` (a bare `uvicorn elenchus.server:app`)."""
    state = public_url.status()
    return {
        "listen": dict(_LISTENING) if _LISTENING else None,
        "public_url": state["configured"],
        "public_url_problem": state["problem"],
        "mail_links_base": public_url.base_url(request),
    }


@app.put("/api/admin/costs/alert")
def admin_set_cost_alert(payload: dict, actor: dict = Depends(auth.require_admin)):
    """Set the daily LLM spend that triggers an alert (`cost_alerts.py`):
    `{"daily_usd": 25}`; 0 turns it off; null goes back to the
    environment variable / default. Alerting only — nothing is cut off."""
    from . import cost_alerts

    reg = get_registry()
    with reg.platform_lock:
        try:
            threshold, source = cost_alerts.set_threshold(
                reg.platform_con(), payload.get("daily_usd")
            )
        except ValueError as e:
            raise HTTPException(422, detail={"user_message": str(e)}) from None
    logger.info(
        "Daily spend alert threshold set to $%.2f (%s) by actor=%s", threshold, source, actor["id"]
    )
    return {"daily_usd": threshold, "source": source}


# ── Infrastructure ledger (cost_ledger.py) ──
#
# Hosting / domain / email charges can't be measured the way LLM tokens
# are: an admin records them from invoices. Payloads are plain dicts —
# `cost_ledger.validate_*` owns the rules and the messages, so the
# route, the CLI and the tests can't drift apart.


def _ledger_call(fn, *args, **kwargs):
    """Run a ledger write under the platform lock, turning its
    ValueError / LookupError into the structured 422 / 404 the UI shows."""
    reg = get_registry()
    with reg.platform_lock:
        try:
            return fn(reg.platform_con(), *args, **kwargs)
        except LookupError as e:
            raise HTTPException(404, str(e)) from None
        except ValueError as e:
            raise HTTPException(422, detail={"user_message": str(e)}) from None


@app.get("/api/admin/costs/ledger")
def admin_cost_ledger(actor: dict = Depends(auth.require_admin)):
    """Every ledger entry (voided ones included, flagged) and every
    recurring charge, with the category vocabulary for the forms."""
    reg = get_registry()
    with reg.platform_lock:
        con = reg.platform_con()
        return {
            "entries": cost_ledger_mod.list_entries(con),
            "recurring": cost_ledger_mod.list_recurring(con),
            "categories": cost_ledger_mod.CATEGORIES,
            "infra_categories": list(cost_ledger_mod.INFRA_CATEGORIES),
            "reconciliation_category": cost_ledger_mod.RECONCILIATION_CATEGORY,
            "provider_imports": provider_report_mod.list_imports(con),
        }


@app.post("/api/admin/costs/provider-report")
def admin_cost_provider_report(payload: dict, actor: dict = Depends(auth.require_admin)):
    """Upload a provider report — the file `elenchus-provider-report`
    writes, off the box, from the LLM provider's own usage and cost
    figures. Replaces the stored rows for the days it covers; the Costs
    tab then shows them beside the platform's own figures."""
    reg = get_registry()
    with reg.platform_lock:
        try:
            result = provider_report_mod.import_report(
                reg.platform_con(), payload, actor_id=actor["id"]
            )
        except provider_report_mod.ProviderReportError as e:
            raise HTTPException(422, detail={"user_message": str(e)}) from None
        audit_log.record(
            reg.platform_con(),
            action=audit_log.UPLOAD,
            actor_id=actor["id"],
            subject="provider usage report",
            detail={
                "kind": "provider_report",
                "import_id": result["import_id"],
                "provider": result["provider"],
                "covers": f"{result['period_from']} to {result['period_to']}",
            },
        )
        return result


@app.post("/api/admin/costs/ledger")
def admin_cost_ledger_add(payload: dict, actor: dict = Depends(auth.require_admin)):
    """Record a charge (or a credit: a negative amount)."""
    return {"entry": _ledger_call(cost_ledger_mod.create_entry, payload, actor_id=actor["id"])}


@app.put("/api/admin/costs/ledger/{entry_id}")
def admin_cost_ledger_edit(
    entry_id: int, payload: dict, actor: dict = Depends(auth.require_admin)
):
    """Correct an entry — e.g. replace an estimate with the invoiced
    amount and clear `estimated`. The change is logged field by field."""
    return {
        "entry": _ledger_call(
            cost_ledger_mod.update_entry, entry_id, payload, actor_id=actor["id"]
        )
    }


@app.post("/api/admin/costs/ledger/{entry_id}/void")
def admin_cost_ledger_void(
    entry_id: int, payload: dict | None = None, actor: dict = Depends(auth.require_admin)
):
    """Take an entry out of every sum. Nothing is deleted."""
    reason = str((payload or {}).get("reason") or "")
    return {
        "entry": _ledger_call(
            cost_ledger_mod.void_entry, entry_id, actor_id=actor["id"], reason=reason
        )
    }


@app.post("/api/admin/costs/ledger/record-recurring")
def admin_cost_ledger_record_recurring(payload: dict, actor: dict = Depends(auth.require_admin)):
    """Enter a month's expected recurring charges as estimated entries.
    Idempotent: charges already recorded for the month are skipped."""
    return _ledger_call(
        cost_ledger_mod.record_recurring_month,
        str(payload.get("month") or ""),
        actor_id=actor["id"],
    )


@app.post("/api/admin/costs/recurring")
def admin_cost_recurring_add(payload: dict, actor: dict = Depends(auth.require_admin)):
    """Add a charge expected every month or year."""
    return {
        "recurring": _ledger_call(cost_ledger_mod.create_recurring, payload, actor_id=actor["id"])
    }


@app.put("/api/admin/costs/recurring/{recurring_id}/end")
def admin_cost_recurring_end(
    recurring_id: int, payload: dict, actor: dict = Depends(auth.require_admin)
):
    """Stop expecting a recurring charge after `ends_on`."""
    return {
        "recurring": _ledger_call(
            cost_ledger_mod.end_recurring,
            recurring_id,
            ends_on=payload.get("ends_on"),
            actor_id=actor["id"],
        )
    }


@app.get("/api/admin/audit")
def admin_audit(actor: dict = Depends(auth.require_admin)):
    """Run the cross-DB / filesystem audit and return the structured
    report. The CLI counterpart (`elenchus audit`) calls the same
    underlying function; this endpoint exists so admin dashboards can
    surface drift without shell access."""
    return audit_mod.audit_platform(DATA_DIR)


@app.put("/api/admin/users/{user_id}/deactivate")
def admin_deactivate_user(user_id: int, actor: dict = Depends(auth.require_admin)):
    """Soft-delete an actor. Their session cookies stop working
    immediately (resolve_auth_token filters on `deactivated_at IS NULL`)
    and login is refused. Per-base contributions remain attributed to
    the actor so historical attribution survives.

    Refuses to deactivate the last active admin (would lock the
    platform out of itself). Refuses to deactivate yourself for the
    same reason — use another admin to do it.
    """
    reg = get_registry()
    con = reg.platform_con()
    target = pdb.find_actor_by_id(con, user_id)
    if target is None:
        raise HTTPException(404, f"Actor #{user_id} not found")
    if target.get("deactivated_at") is not None:
        return {"status": "already_deactivated", "id": user_id}
    if user_id == actor["id"]:
        raise HTTPException(400, "Cannot deactivate yourself")
    if target["kind"] == "admin" and pdb.count_active_admins(con) <= 1:
        raise HTTPException(400, "Cannot deactivate the last active admin")
    with reg.platform_lock:
        pdb.deactivate_actor(con, user_id)
        pdb.revoke_actor_sessions(con, user_id)
    logger.info("Actor #%d deactivated by admin #%d", user_id, actor["id"])
    return {"status": "deactivated", "id": user_id}


class ChangeRoleRequest(BaseModel):
    role: str


@app.put("/api/admin/users/{user_id}/role")
def admin_change_user_role(
    user_id: int,
    req: ChangeRoleRequest,
    actor: dict = Depends(auth.require_admin),
):
    """Move a person between `admin`, `researcher`, `user` and `judge`.
    The actor keeps their id, so everything they did (studies set up,
    participants enrolled, dialectics owned) stays theirs, and the
    change applies from their next request — no re-login.

    Refuses: your own role (another admin changes it, so nobody locks
    themselves out by accident); demoting the last active admin; the
    platform's own identities (participants, the opponent, system);
    and **any change to or from `judge` once judging work has been
    assigned** — a judge promoted to researcher or admin would see the
    unblinded study data for texts they are rating.
    """
    reg = get_registry()
    con = reg.platform_con()
    role = (req.role or "").strip().lower()
    if role not in pdb.ASSIGNABLE_KINDS:
        raise HTTPException(
            422,
            detail={"user_message": "Choose one of: " + ", ".join(pdb.ASSIGNABLE_KINDS) + "."},
        )
    target = pdb.find_actor_by_id(con, user_id)
    if target is None:
        raise HTTPException(404, f"Actor #{user_id} not found")
    if target["kind"] not in pdb.ASSIGNABLE_KINDS:
        raise HTTPException(
            400,
            detail={"user_message": f"A {target['kind']} account's role can't be changed."},
        )
    if target["kind"] == role:
        return {"status": "unchanged", "id": user_id, "role": role}
    if user_id == actor["id"]:
        raise HTTPException(
            400, detail={"user_message": "You can't change your own role — ask another admin."}
        )
    if (
        target["kind"] == "admin"
        and target.get("deactivated_at") is None
        and pdb.count_active_admins(con) <= 1
    ):
        raise HTTPException(
            400,
            detail={"user_message": "This is the last active admin; promote someone else first."},
        )
    if "judge" in (target["kind"], role) and pdb.count_judging_assignments(con, user_id) > 0:
        raise HTTPException(
            409,
            detail={
                "user_message": (
                    "This account has judging work assigned. Changing its role would break "
                    "the blinding of those ratings, so it isn't allowed."
                )
            },
        )
    with reg.platform_lock:
        pdb.update_actor_kind(con, user_id, role)
    logger.info(
        "Actor #%d role changed %s -> %s by admin #%d", user_id, target["kind"], role, actor["id"]
    )
    return {"status": "changed", "id": user_id, "role": role, "previous_role": target["kind"]}


@app.put("/api/admin/users/{user_id}/reactivate")
def admin_reactivate_user(
    user_id: int,
    require_password_change: bool = False,
    actor: dict = Depends(auth.require_admin),
):
    """Undo a deactivation. The actor can log in again; previously-revoked
    session cookies are NOT restored (they log in fresh). With
    `require_password_change=true`, they're forced to set a new password at
    that next login (use this when the deactivation was security-related)."""
    reg = get_registry()
    con = reg.platform_con()
    target = pdb.find_actor_by_id(con, user_id)
    if target is None:
        raise HTTPException(404, f"Actor #{user_id} not found")
    if target.get("deactivated_at") is None:
        return {"status": "already_active", "id": user_id}
    with reg.platform_lock:
        pdb.reactivate_actor(con, user_id)
        if require_password_change:
            pdb.set_must_change_password(con, user_id, True)
    logger.info(
        "Actor #%d reactivated by admin #%d (require_password_change=%s)",
        user_id,
        actor["id"],
        require_password_change,
    )
    return {
        "status": "reactivated",
        "id": user_id,
        "require_password_change": require_password_change,
    }


@app.post("/api/admin/users/{user_id}/reset-password")
def admin_reset_password(
    user_id: int, request: Request, actor: dict = Depends(auth.require_admin)
):
    """Admin-initiated password reset. Issues a 24h one-time reset link,
    force-logs-out the user immediately (revokes their sessions), emails the
    link if SMTP is configured, and ALWAYS returns the shareable link so it
    works without email."""
    from . import email_service

    reg = get_registry()
    con = reg.platform_con()
    target = pdb.find_actor_by_id(con, user_id)
    if target is None:
        raise HTTPException(404, f"Actor #{user_id} not found")
    if not target.get("email"):
        raise HTTPException(400, "This account has no email to send a reset link to.")
    token = auth.issue_password_reset(user_id, ttl=auth.ADMIN_RESET_TTL, created_by=actor["id"])
    with reg.platform_lock:
        pdb.revoke_actor_sessions(con, user_id)  # admin reset = force logout now
    base_url = public_url.base_url(request)
    emailed = email_service.active_backend() == "smtp"
    try:
        email_service.send_password_reset_email(token, target["email"], base_url)
    except Exception:
        logger.exception("Failed to send admin password-reset email")
        emailed = False
    logger.info("Admin #%d issued a password reset for actor #%d", actor["id"], user_id)
    return {
        "status": "reset_issued",
        "id": user_id,
        "reset_url": link_codes.link(base_url, "reset", token),
        "emailed": emailed,
        "email": target["email"],
    }


@app.get("/api/admin/users")
def admin_list_users(actor: dict = Depends(auth.require_admin)):
    """List all actors. Returns id, kind, email, display_name,
    deactivated_at — never password_hash."""
    rows = pdb.list_actors(get_registry().platform_con(), include_deactivated=True)
    return {
        "users": [
            {
                "id": r["id"],
                "kind": r["kind"],
                "email": r["email"],
                "display_name": r["display_name"],
                "created_at": str(r["created_at"]) if r["created_at"] else None,
                "deactivated_at": str(r["deactivated_at"]) if r["deactivated_at"] else None,
            }
            for r in rows
        ]
    }


# ─── Study harness: participant session tokens (Phase D) ─────────────


@app.post("/api/admin/study/tokens")
def admin_issue_participant_token(
    req: ParticipantTokenRequest,
    actor: dict = Depends(auth.require_researcher),
):
    """Researcher issues one participant token. Creates a fresh
    `kind='participant'` actor with no password (the token itself is
    the credential — single-use, single-session) and binds the new
    token to it.

    The condition column drives the within-subjects design: the same
    physical participant gets one token for the Elenchus condition
    and one for the baseline condition, issued separately so the
    researcher controls condition order.
    """
    if req.condition not in ("elenchus", "baseline"):
        raise HTTPException(400, "condition must be 'elenchus' or 'baseline'")
    if not req.study_id.strip():
        raise HTTPException(400, "study_id is required")
    if not req.display_name.strip():
        raise HTTPException(400, "display_name is required")

    reg = get_registry()
    con = reg.platform_con()
    token = auth.generate_token()
    with reg.platform_lock:
        # Create the participant actor first — passwordless. The token
        # IS the credential; consuming it issues a session cookie tied
        # to this actor.
        participant_id = pdb.create_actor(
            con,
            kind="participant",
            email=None,
            display_name=req.display_name.strip(),
            password_hash=None,
        )
        pdb.create_participant_token(
            con,
            token=token,
            actor_id=participant_id,
            study_id=req.study_id.strip(),
            condition=req.condition,
            issued_by=actor["id"],
            scheduled_start=req.scheduled_start,
            scheduled_end=req.scheduled_end,
            notes=(req.notes or "").strip(),
            topic_title=(req.topic_title or "").strip(),
            topic_brief=(req.topic_brief or "").strip(),
        )
    logger.info(
        "Issued participant token: study=%s condition=%s topic=%r actor=%d (by %d)",
        req.study_id,
        req.condition,
        (req.topic_title or "").strip(),
        participant_id,
        actor["id"],
    )
    return {
        "token": token,
        "participant_actor_id": participant_id,
        "study_id": req.study_id,
        "condition": req.condition,
        "display_name": req.display_name,
        "topic_title": (req.topic_title or "").strip(),
    }


@app.get("/api/admin/study/tokens")
def admin_list_participant_tokens(
    study_id: str | None = None,
    condition: str | None = None,
    actor: dict = Depends(auth.require_researcher),
):
    """List participant tokens, newest first. Filter by `study_id`
    and/or `condition` for cohort views."""
    return {
        "tokens": pdb.list_participant_tokens(
            get_registry().platform_con(),
            study_id=study_id,
            condition=condition,
        )
    }


@app.delete("/api/admin/study/tokens/{token}")
def admin_void_participant_token(
    token: str,
    actor: dict = Depends(auth.require_researcher),
):
    """Void a still-scheduled token. Idempotent — a token that's
    already been used / voided / expired returns 404."""
    reg = get_registry()
    with reg.platform_lock:
        ok = pdb.void_participant_token(reg.platform_con(), token)
    if not ok:
        raise HTTPException(404, "Token not found or already used / voided")
    return {"status": "voided", "token": token}


def _public_config(config: dict | None) -> dict | None:
    """A study's setup as the API hands it out: the seed itself never
    leaves the server (with it, the session administrator could compute
    every participant's sequence); its hash, the list's hash and who set
    it do."""
    if config is None:
        return None
    hidden = {"allocation_seed", "allocation_seed_set_by", "allocation_seed_set_at", "planned_n"}
    out = {k: v for k, v in config.items() if k not in hidden}
    seed = config.get("allocation_seed") or ""
    n = int(config.get("planned_n") or 48)
    out["allocation"] = {
        "seeded": bool(seed),
        "planned_n": n,
        "seed_sha256": study_enrolment.seed_hash(seed) if seed else None,
        "list_sha256": (
            study_enrolment.allocation_hash(study_enrolment.allocation_list(seed, n))
            if seed
            else None
        ),
        "set_by": config.get("allocation_seed_set_by"),
        "set_at": config.get("allocation_seed_set_at"),
    }
    return out


class AllocationSeedRequest(BaseModel):
    """Body for `POST /api/admin/study/{study_id}/allocation-seed`."""

    seed: str
    planned_n: int = 48


@app.post("/api/admin/study/{study_id}/allocation-seed")
def admin_set_allocation_seed(
    study_id: str, req: AllocationSeedRequest, actor: dict = Depends(auth.require_researcher)
):
    """Set a study's allocation seed, once, before anyone is enrolled by
    block (Registered Report §2.1). Meant to be done by a team member who
    will not administer sessions; the platform records who. From then on
    enrolment allocates from the seeded list and keeps each participant's
    sequence hidden until *Schedule session 1*. Returns the two hashes to
    deposit."""
    reg = get_registry()
    con = reg.platform_con()
    if any(p["allocation"] == "block" for p in pdb.list_study_participants(con, study_id)):
        raise HTTPException(
            409,
            {
                "user_message": "Participants have already been allocated in this study; "
                "the seed has to be set before the first enrolment."
            },
        )
    try:
        with reg.platform_lock:
            config = pdb.set_allocation_seed(
                con,
                study_id=study_id,
                seed=req.seed,
                planned_n=req.planned_n,
                actor_id=actor["id"],
            )
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except ValueError as e:
        raise HTTPException(409, {"user_message": str(e)}) from None
    public = _public_config(config)
    logger.info(
        "Allocation seed set: study=%s planned_n=%d seed_sha256=%s list_sha256=%s (by %d)",
        study_id,
        req.planned_n,
        public["allocation"]["seed_sha256"],
        public["allocation"]["list_sha256"],
        actor["id"],
    )
    return public["allocation"]


@app.get("/api/admin/study/configs")
def admin_list_study_configs(actor: dict = Depends(auth.require_researcher)):
    return {
        "studies": [
            _public_config(c) for c in pdb.list_study_configs(get_registry().platform_con())
        ],
        # What a study with no task length of its own gets.
        "default_task_minutes": _task_minutes(),
    }


def _check_development_flag(con, study_id: str, before: dict | None, development: bool) -> None:
    """The development flag is a property of a study's *records*: it
    says whether the team may open them. So it is set at setup and fixed
    once anyone has been enrolled or issued a link — flipping an
    ordinary study to development afterwards would open real
    participants' records, and flipping a development study back would
    strand the team's own. And a seeded study is a registered one: never
    development."""
    was = bool(before["development"]) if before else False
    if development == was:
        return
    if development and before and before.get("allocation_seed"):
        raise HTTPException(
            422,
            {
                "user_message": "This study has an allocation seed, so it is a registered "
                "study; it can't be marked as a development study."
            },
        )
    if before and (
        pdb.list_study_participants(con, study_id)
        or pdb.list_participant_tokens(con, study_id=study_id)
    ):
        raise HTTPException(
            409,
            {
                "user_message": "Whether a study is a development study is fixed once "
                "anyone has been enrolled in it. Set up a new study instead."
            },
        )


@app.put("/api/admin/study/{study_id}/config")
def admin_set_study_config(
    study_id: str,
    req: StudyConfigRequest,
    actor: dict = Depends(auth.require_researcher),
):
    """Set up (or edit) a study: its two topics and the minimum gap
    between a participant's sessions.

    Topics are copied onto each participant's links when they are
    enrolled, so editing them here affects **future enrolments only** —
    a participant already holding links keeps the wording they were
    issued. The gap, by contrast, is read when a second link is opened."""
    study_id = study_id.strip()
    if not study_id:
        raise HTTPException(400, "study_id is required")
    if not req.topic_a_title.strip() or not req.topic_b_title.strip():
        raise HTTPException(400, "Both topics need a title")
    if req.topic_a_title.strip() == req.topic_b_title.strip():
        raise HTTPException(400, "The two topics must be different")
    if req.min_gap_hours < 0:
        raise HTTPException(400, "min_gap_hours can't be negative")
    if req.task_minutes is not None and not 1 <= req.task_minutes <= 600:
        raise HTTPException(400, "task_minutes must be between 1 and 600 (or empty)")
    if req.max_gap_days is not None and req.max_gap_days < 0:
        raise HTTPException(400, "max_gap_days must be 0 (no maximum) or more")
    reg = get_registry()
    before = pdb.find_study_config(reg.platform_con(), study_id)
    _check_development_flag(reg.platform_con(), study_id, before, req.development)
    with reg.platform_lock:
        config = pdb.upsert_study_config(
            reg.platform_con(),
            study_id=study_id,
            topic_a_title=req.topic_a_title.strip(),
            topic_a_brief=req.topic_a_brief.strip(),
            topic_b_title=req.topic_b_title.strip(),
            topic_b_brief=req.topic_b_brief.strip(),
            min_gap_hours=req.min_gap_hours,
            task_minutes=req.task_minutes,
            max_gap_days=req.max_gap_days if req.max_gap_days is not None else 21,
            development=req.development,
            actor_id=actor["id"],
        )
    logger.info(
        "Study config set: study=%s topics=(%r, %r) min_gap_hours=%d task_minutes=%s "
        "(was %s) development=%s (by %d)",
        study_id,
        config["topics"]["A"]["title"],
        config["topics"]["B"]["title"],
        config["min_gap_hours"],
        config["task_minutes"],
        before["task_minutes"] if before else "—",
        config["development"],
        actor["id"],
    )
    return {**_public_config(config), "default_task_minutes": _task_minutes()}


@app.get("/api/admin/study/{study_id}/config")
def admin_get_study_config(study_id: str, actor: dict = Depends(auth.require_researcher)):
    config = _public_config(pdb.find_study_config(get_registry().platform_con(), study_id))
    if config is None:
        raise HTTPException(404, f"Study '{study_id}' has not been set up")
    return config


def _pair_window(
    con, first: dict | None, second: dict | None, max_gap_days: int | None
) -> dict | None:
    """Where a participant's pair stands against the study's maximum gap
    (Registered Report §2.1): when the window closes, and whether the
    second session opened after it (`straddled`). None until the first
    session has ended, or when the study sets no maximum."""
    if not max_gap_days or not first or not first.get("closed_at"):
        return None
    from datetime import timedelta

    closes_at = first["closed_at"] + timedelta(days=int(max_gap_days))
    opened_at = second.get("opened_at") if second else None
    now = con.execute("SELECT CAST(CURRENT_TIMESTAMP AS TIMESTAMP)").fetchone()[0]
    return {
        "max_gap_days": int(max_gap_days),
        "closes_at": closes_at,
        "straddled": bool(opened_at and opened_at > closes_at),
        "closed": opened_at is None and now > closes_at,
    }


_CONCEALED_KEYS = ("first_condition", "first_topic", "block_index")


def _participant_view(con, participant: dict) -> dict:
    """A roster row: the participant, their allocation and screening
    covariates, their two sessions with link, status, whether a text has
    been submitted and any deviations logged, and where the pair stands
    against the study's maximum gap. While a participant's sequence is
    hidden (seeded study, session 1 not yet scheduled) the row carries
    neither the cell nor any link."""
    if participant.get("revealed_at") is None:
        return {
            **{k: v for k, v in participant.items() if k not in _CONCEALED_KEYS},
            "concealed": True,
            "sessions": [],
            "window": None,
            # Consent comes before the sequence is revealed, so the hidden
            # row carries it too (it says nothing of the allocation) — and
            # the participant's one link, which is the first thing sent.
            "consent": consent.roster_view(con, participant),
            "page_token": participant_page.token_for(con, participant["id"]),
            "withdrawn": withdrawal.participant_state(con, participant["id"]),
            "release": material_review.summary(con, participant),
        }
    sessions = []
    rows: dict[int, dict | None] = {1: None, 2: None}
    for period in (1, 2):
        token = pdb.find_participant_period_token(con, participant["id"], period)
        if token is None:
            continue
        session = pdb.find_study_session(con, token["session_id"]) if token["session_id"] else None
        rows[period] = session
        gate = pdb.second_session_gate(con, token) if token["status"] == "scheduled" else None
        sessions.append(
            {
                "period": period,
                "condition": token["condition"],
                "topic_title": token["topic_title"],
                "token": token["token"],
                "token_status": token["status"],
                "session_id": token["session_id"],
                "session_state": session["state"] if session else None,
                "text_submitted": bool(
                    session and pdb.find_study_text_for_session(con, session["id"]) is not None
                ),
                "gate": gate,
                "deviations": (
                    pdb.list_session_deviations(con, session_id=session["id"]) if session else []
                ),
                **_session_record_view(con, session),
                # Against the study's designated model, if it has one:
                # what the provider reported for this session's calls.
                "model": (
                    designated_model.session_models(
                        con, participant["study_id"], session["actor_id"]
                    )
                    if session
                    else None
                ),
                # Turns of the task the opponent answered in prose only:
                # no claims, no tensions recorded (reply_structure.py).
                "prose_only_turns": (
                    reply_structure.for_session(con, session["id"], session.get("base_id"))
                    if session
                    else []
                ),
            }
        )
    config = pdb.find_study_config(con, participant["study_id"]) or {}
    window = _pair_window(con, rows[1], rows[2], config.get("max_gap_days"))
    return {
        **participant,
        "concealed": False,
        "sessions": sessions,
        "window": window,
        "consent": consent.roster_view(con, participant),
        "page_token": participant_page.token_for(con, participant["id"]),
        "withdrawn": withdrawal.participant_state(con, participant["id"]),
        # Their review of their own material before open release: where
        # it stands and how much is affected — never which, never content.
        "release": material_review.summary(con, participant),
        **_block_view(con, participant),
    }


def _block_view(con, participant: dict) -> dict:
    """A revealed participant's allocation block (1, 2, 3, … in enrolment
    order; None for someone placed by hand) and that block's pre-block
    probe run, if the study has a probe set — what the session protocol
    has the administrator check before a first session."""
    if participant.get("allocation") != "block":
        return {"block": None, "block_probe": None}
    study_id = participant["study_id"]
    index = participant.get("block_index")
    if index is None:
        # Only a seeded study stores the place in the list; without a seed
        # it is the number of block-allocated enrolments before this one.
        index = con.execute(
            "SELECT count(*) FROM study_participants WHERE study_id = ? "
            "AND allocation = 'block' AND id < ?",
            [study_id, participant["id"]],
        ).fetchone()[0]
    block = int(index) // study_enrolment.BLOCK_SIZE + 1
    if drift_probe.current_set(con, study_id) is None:
        return {"block": block, "block_probe": None}
    run = drift_probe.block_runs(con, study_id).get(block)
    return {
        "block": block,
        "block_probe": {
            "done": run is not None,
            "run_id": run["id"] if run else None,
            "finished_at_utc": (drift_probe.describe_run(run)["finished_at_utc"] if run else None),
            "flagged": run["flagged"] if run else None,
        },
    }


def _session_record_view(con, session: dict | None) -> dict:
    """What a roster row says about a session's clock and its log: where
    the clock stands while the task is running (`clock`, None otherwise),
    every pause and amount of time given back (`adjustments`), and the
    administrator's log entry if one has been saved (`log`)."""
    if session is None:
        return {"clock": None, "adjustments": [], "log": None}
    clock = None
    if session["state"] == "active":
        clock = {**_task_clock(session), "task_seconds": _task_limit_seconds(session)}
    entry = session_log.latest(con, session["id"])
    return {
        "clock": clock,
        "adjustments": session_clock.describe(con, session["id"]),
        "log": (
            {
                "consent_confirmed": entry["consent_confirmed"],
                "logged_by_name": entry["logged_by_name"],
                "logged_at_utc": session_log.describe(entry)["logged_at_utc"],
            }
            if entry
            else None
        ),
    }


def _issue_participant_links(con, config: dict, participant: dict, cell, issued_by: int) -> None:
    """Both of a participant's session links, from their cell. One
    passwordless actor per link, as for hand-issued tokens: the actor is
    the session's identity, the participant row the person's."""
    study_id = participant["study_id"]
    code = participant["participant_code"]
    for plan in study_enrolment.session_plan(cell):
        topic = config["topics"][plan["topic"]]
        session_actor = pdb.create_actor(
            con,
            kind="participant",
            email=None,
            display_name=f"{code} · session {plan['period']}",
            password_hash=None,
        )
        pdb.create_participant_token(
            con,
            token=auth.generate_token(),
            actor_id=session_actor,
            study_id=study_id,
            condition=plan["condition"],
            issued_by=issued_by,
            topic_title=topic["title"],
            topic_brief=topic["brief"],
            participant_id=participant["id"],
            period=plan["period"],
        )


class ScheduleRequest(BaseModel):
    """Optional body for `POST …/participants/{pid}/schedule`. With
    `researcher_statement`, scheduling also makes the researcher's
    statement on the participant's consent form, under the name of
    whoever is scheduling — one act instead of two (the page shows the
    statement's text before it is confirmed)."""

    researcher_statement: bool = False


@app.post("/api/admin/study/{study_id}/participants/{participant_id}/schedule")
def admin_schedule_participant(
    study_id: str,
    participant_id: int,
    background: BackgroundTasks,
    req: ScheduleRequest | None = None,
    actor: dict = Depends(auth.require_researcher),
):
    """Schedule a participant's first session: reveal their sequence and
    issue both links (Registered Report §2.1 — the sequence is revealed
    to the session administrator only now). Only for a participant whose
    sequence is still hidden."""
    reg = get_registry()
    con = reg.platform_con()
    participant = pdb.find_study_participant(con, participant_id)
    if participant is None or participant["study_id"] != study_id:
        raise HTTPException(404, "Participant not found")
    if participant["revealed_at"] is not None:
        raise HTTPException(
            409, {"user_message": "This participant's session 1 is already scheduled"}
        )
    if withdrawal.is_withdrawn(con, participant_id):
        raise HTTPException(
            409,
            {
                "status": "withdrawn",
                "user_message": f"{participant['participant_code']} has withdrawn from the "
                "study: nothing more is scheduled for them.",
            },
        )
    # No consent, no session: in a study with a consent form, the
    # sequence is not revealed and no link is issued before the form is in.
    if consent.missing(con, study_id, participant_id):
        logger.info(
            "Scheduling held for consent: study=%s code=%s",
            study_id,
            participant["participant_code"],
        )
        raise HTTPException(409, _consent_required_for_staff(participant))
    config = pdb.find_study_config(con, study_id)
    cell = study_enrolment.Cell(participant["first_condition"], participant["first_topic"])
    with reg.platform_lock:
        revealed = pdb.reveal_participant(con, participant_id, actor["id"])
        if revealed is None:
            raise HTTPException(
                409, {"user_message": "This participant's session 1 is already scheduled"}
            )
        _issue_participant_links(con, config, revealed, cell, actor["id"])
        if req is not None and req.researcher_statement:
            # Already made, or a form without one: nothing to add.
            with contextlib.suppress(consent.ConsentConflict):
                consent.researcher_statement(con, participant=revealed, actor=actor)
    logger.info(
        "Session 1 scheduled: study=%s code=%s sequence=%s cell=%s (revealed by %d)",
        study_id,
        participant["participant_code"],
        study_enrolment.sequence_letter(cell),
        cell.key,
        actor["id"],
    )
    # The block's probe run and the model check are the platform's to
    # remember, not the administrator's (`_model_upkeep`).
    _model_upkeep(study_id, revealed, actor, background)
    return _participant_view(con, revealed)


@app.post("/api/admin/study/{study_id}/participants")
def admin_enrol_participant(
    study_id: str,
    req: EnrolParticipantRequest,
    background: BackgroundTasks,
    actor: dict = Depends(auth.require_researcher),
):
    """Enrol one person in the crossover: allocate their cell, and issue
    both of their session links in one step.

    The cell — which condition and which topic they meet first — is
    drawn by permuted-block randomization (`study_enrolment.next_cell`)
    unless the researcher places them by hand. Doing both links here,
    rather than issuing tokens one at a time, is what guarantees a
    participant gets each condition once and each topic once, and that
    their two sessions are linked in the data."""
    if not req.display_name.strip():
        raise HTTPException(400, "display_name is required")
    manual = req.first_condition is not None or req.first_topic is not None
    if manual and (req.first_condition is None or req.first_topic is None):
        raise HTTPException(400, "Set both first_condition and first_topic, or neither")
    for field in ("ontology_experience", "prior_llm_use"):
        if getattr(req, field) not in pdb.SCREENING_LEVELS[field]:
            raise HTTPException(
                400,
                f"{field} must be one of "
                f"{', '.join(v or 'empty' for v in pdb.SCREENING_LEVELS[field])}",
            )

    reg = get_registry()
    con = reg.platform_con()
    config = pdb.find_study_config(con, study_id)
    if config is None:
        raise HTTPException(
            409, f"Set up study '{study_id}' (its two topics) before enrolling participants"
        )

    seed = config.get("allocation_seed") or ""
    with reg.platform_lock:
        existing = pdb.list_study_participants(con, study_id)
        by_block = [p for p in existing if p["allocation"] == "block"]
        block_index = None
        if manual:
            try:
                cell = study_enrolment.Cell(req.first_condition, req.first_topic)
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
        elif seed:
            # The seeded list: this participant's place is the number of
            # block-allocated enrolments before them. Their sequence
            # stays hidden until session 1 is scheduled.
            block_index = len(by_block)
            cell = study_enrolment.cell_at(seed, block_index)
        else:
            cell = study_enrolment.next_cell(
                [study_enrolment.Cell(p["first_condition"], p["first_topic"]) for p in by_block]
            )
        concealed = bool(seed) and not manual
        code = study_enrolment.participant_code(len(existing) + 1)
        participant_id = pdb.create_study_participant(
            con,
            study_id=study_id,
            participant_code=code,
            display_name=req.display_name.strip(),
            first_condition=cell.first_condition,
            first_topic=cell.first_topic,
            allocation="manual" if manual else "block",
            ontology_experience=req.ontology_experience,
            prior_llm_use=req.prior_llm_use,
            nominated_topic=req.nominated_topic,
            enrolled_by=actor["id"],
            notes=(req.notes or "").strip(),
            block_index=block_index,
            revealed=not concealed,
        )
        if not concealed:
            participant = pdb.find_study_participant(con, participant_id)
            _issue_participant_links(con, config, participant, cell, actor["id"])
        # Their one personal link (participant_page.py): consent, then
        # each session, from a page of their own.
        participant_page.ensure(
            con, participant=pdb.find_study_participant(con, participant_id), actor_id=actor["id"]
        )
        # In a study with a consent form, a consent request is opened with
        # them too (its own link still works; the page is what is sent).
        if consent.required(con, study_id):
            consent.issue_link(
                con,
                participant=pdb.find_study_participant(con, participant_id),
                actor_id=actor["id"],
            )
    logger.info(
        "Enrolled participant: study=%s code=%s allocation=%s %s (by %d)",
        study_id,
        code,
        "manual" if manual else "block",
        "sequence hidden until scheduled" if concealed else f"cell={cell.key}",
        actor["id"],
    )
    enrolled = pdb.find_study_participant(con, participant_id)
    if not concealed:
        # With no seed there is no scheduling step, so this is the moment
        # (a seeded study's comes when session 1 is scheduled).
        _model_upkeep(study_id, enrolled, actor, background)
    return _participant_view(con, enrolled)


@app.get("/api/admin/study/{study_id}/participants")
def admin_list_study_participants(study_id: str, actor: dict = Depends(auth.require_researcher)):
    """The study roster, in enrolment order, with each cell's count so
    the researcher can see the balance at a glance."""
    reg = get_registry()
    con = reg.platform_con()
    participants = pdb.list_study_participants(con, study_id)
    if participants:
        # Each row carries the code beside the name: this is the
        # identifier register on screen, and looking at it is logged —
        # once an hour per person and study, since the page reloads it
        # after every action (audit_log.record_once).
        with reg.platform_lock:
            audit_log.record_once(
                con,
                action=audit_log.REGISTER_VIEWED,
                actor_id=actor["id"],
                subject=audit_log.REGISTER_SUBJECT,
                study_id=study_id,
                detail={"participants": len(participants)},
            )
    cells = {c.key: 0 for c in study_enrolment.ALL_CELLS}
    for p in participants:
        if p["revealed_at"] is None:
            continue  # a hidden sequence must not show in the balance either
        cells[study_enrolment.Cell(p["first_condition"], p["first_topic"]).key] += 1
    views = [_participant_view(con, p) for p in participants]
    return {
        "study_id": study_id,
        "participants": views,
        "cell_counts": cells,
        # What is waiting, and on whom — so nobody has to read every row
        # to find out what to do next (`_study_todo`).
        "todo": _study_todo(con, study_id, views),
    }


# ── What the platform does for itself, and what it asks of the staff ──
#
# The study's design constraint: running a session must not ask more of
# the administrator than it has to. So the things the protocol has them
# "check" are done by the platform on events it already sees — a
# participant scheduled or enrolled — and what is left for a person to do
# is listed for them, not left to be found.


async def _background_model_check(study_id: str, actor_id: int) -> None:
    """Ask the provider which model answers and record it, on the
    platform's own initiative. Never raises."""
    try:
        requested = opponent.model
        result = await opponent.async_which_model(actor_id=actor_id)
        reg = get_registry()
        with reg.platform_lock:
            designated_model.record_check(
                reg.platform_con(),
                study_id=study_id,
                actor_id=actor_id,
                requested=requested,
                reported=result.response_model,
                ok=result.ok,
                error=result.error_message or "",
                request_id=result.request_id,
            )
    except Exception:
        logger.exception("automatic model check failed for study %s; continuing", study_id)


def _model_upkeep(
    study_id: str, participant: dict, actor: dict, background: BackgroundTasks
) -> dict:
    """Called when a participant is scheduled (or, without a seed,
    enrolled): if their allocation block has had no completed probe run,
    start it; otherwise, if the designated model has not been verified
    since something changed, ask the provider. Both run after the
    response has gone. It starts nothing in a study without a designated
    model, or while the application is set to another model (the roster
    says so in red), and it never raises: a fault here must not cost an
    enrolment."""
    started = {"probe_run": None, "model_check": False}
    try:
        reg = get_registry()
        con = reg.platform_con()
        if designated_model.current(con, study_id) is None:
            return started
        state = designated_model.status(con, study_id, configured=opponent.model)["state"]
        if state == designated_model.STATE_NOT_SET:
            return started
        block = _block_view(con, participant)["block"]
        needs_run = (
            block is not None
            and drift_probe.current_set(con, study_id) is not None
            and block not in drift_probe.block_runs(con, study_id)
        )
        if needs_run and not drift_probe.busy():
            with reg.platform_lock:
                run = drift_probe.start_run(
                    con,
                    study_id=study_id,
                    purpose="block",
                    block=block,
                    actor_id=actor["id"],
                    configured=opponent.model,
                    temperature=opponent.temperature,
                    prompt=opponent._prompt_identity("elenchus"),
                    elenchus_version=elenchus_version,
                )
            background.add_task(drift_probe.execute, run["id"], opponent=opponent, reg=reg)
            started["probe_run"] = run["id"]
            logger.info(
                "Probe run %d started by the platform for block %d of %s (on %s being "
                "scheduled or enrolled)",
                run["id"],
                block,
                study_id,
                participant["participant_code"],
            )
        elif state == designated_model.STATE_UNVERIFIED:
            background.add_task(_background_model_check, study_id, actor["id"])
            started["model_check"] = True
            logger.info("Model check started by the platform for %s", study_id)
    except Exception:
        logger.exception("model upkeep failed for study %s; continuing", study_id)
    return started


async def _probe_series(first_run_id: int, study_id: str, more: int, actor_id: int) -> None:
    """Execute a started baseline run and then `more` further ones, one
    after another — the whole baseline from one press. Stops at the first
    run that does not complete: a provider that is failing is not asked
    another twenty-five questions."""
    reg = get_registry()
    run = await drift_probe.execute(first_run_id, opponent=opponent, reg=reg)
    for _ in range(more):
        if run is None or run["status"] != "completed":
            logger.warning("Baseline series for %s stopped: a run did not complete", study_id)
            return
        try:
            with reg.platform_lock:
                nxt = drift_probe.start_run(
                    reg.platform_con(),
                    study_id=study_id,
                    purpose="baseline",
                    block=None,
                    actor_id=actor_id,
                    configured=opponent.model,
                    temperature=opponent.temperature,
                    prompt=opponent._prompt_identity("elenchus"),
                    elenchus_version=elenchus_version,
                )
        except Exception as exc:
            logger.warning("Baseline series for %s stopped: %s", study_id, exc)
            return
        run = await drift_probe.execute(nxt["id"], opponent=opponent, reg=reg)


def _study_todo(con, study_id: str, views: list[dict]) -> list[dict]:
    """What is waiting in a study, in the order to deal with it. Each
    item says **who** it is waiting on — `you` (the person at the
    screen), `participant`, or `platform` (it is doing it now) — and what
    to do, in a sentence. Read from the same rows the roster shows; it
    writes nothing."""
    todo: list[dict] = []

    def add(who: str, text: str, *, code: str | None = None, urgent: bool = False) -> None:
        todo.append({"who": who, "text": text, "participant_code": code, "urgent": urgent})

    model = designated_model.status(con, study_id, configured=opponent.model)
    if model["state"] in (designated_model.STATE_NOT_SET, designated_model.STATE_DIFFERS):
        add("you", f"The designated model is not active. {model['message']}", urgent=True)
    panel_set = drift_probe.current_set(con, study_id, with_spec=True)
    if panel_set is not None and model["designated"]:
        base = drift_probe.baseline(
            con,
            study_id,
            set_sha256=panel_set["sha256"],
            model=model["designated"],
            planned=panel_set["spec"]["baseline_runs"],
        )
        if not base["ready"]:
            add(
                "platform" if drift_probe.busy() else "you",
                f"The probe set's baseline has {base['runs']} of {base['planned']} runs"
                + (
                    ": a run is under way."
                    if drift_probe.busy()
                    else ": press Run the baseline under Model and probe set."
                ),
            )
    for row in withdrawal.unfinished(con, study_id):
        who = row["participant_code"] or "a judge"
        add(
            "you",
            f"The erasure of {who}'s data was begun and did not finish: press Withdraw on "
            "their row again (an administrator), and it will complete.",
            code=row["participant_code"],
            urgent=True,
        )
    flagged_blocks = set()
    for view in views:
        code = view["participant_code"]
        gone = view.get("withdrawn")
        if gone and gone["data"] == withdrawal.DATA_ERASED:
            continue  # nothing of theirs is left to do anything about
        c = view.get("consent") or {}
        if gone:
            c = {}  # stopped, data kept: no consent to chase, nothing to schedule
            view = {**view, "concealed": False, "sessions": view.get("sessions") or []}
        over = bool(view.get("sessions")) and all(
            se["session_state"] in ("complete", "interrupted", "expired")
            for se in view["sessions"]
        )
        if c.get("required") and c.get("state") != "given" and not over:
            add(
                "participant",
                f"{code} has not completed the consent form — send (or re-send) their link.",
                code=code,
            )
            continue
        if view.get("concealed"):
            add("you", f"{code}: schedule session 1 when a date is agreed.", code=code)
            continue
        if (
            c.get("state") == "given"
            and c.get("researcher_statement_expected")
            and not c.get("researcher")
        ):
            add(
                "you", f"{code}: make the researcher's statement on their consent form.", code=code
            )
        probe = view.get("block_probe")
        sessions = view.get("sessions") or []
        not_begun = sessions and sessions[0]["session_state"] is None
        if probe and view.get("block") not in flagged_blocks:
            if not probe["done"] and not_begun:
                flagged_blocks.add(view["block"])
                add(
                    "platform" if drift_probe.busy() else "you",
                    f"Block {view['block']} has had no completed probe run"
                    + (
                        ": one is under way."
                        if drift_probe.busy()
                        else ": press Run before block under Model and probe set, "
                        "and postpone the session if it cannot be made."
                    ),
                    urgent=not drift_probe.busy(),
                )
            elif probe["done"] and probe["flagged"]:
                flagged_blocks.add(view["block"])
                add(
                    "you",
                    f"Block {view['block']}'s probe run flagged drift: tell the study lead.",
                    urgent=True,
                )
        for se in sessions:
            label = f"{code} session {se['period']}"
            if se.get("model") and se["model"]["differs"]:
                add(
                    "you",
                    f"{label} was answered by {', '.join(se['model']['differs'])}, not the "
                    "designated model: tell the study lead today.",
                    code=code,
                    urgent=True,
                )
            if (se.get("clock") or {}).get("paused"):
                add(
                    "you",
                    f"{label}: the clock is paused — resume it when they are ready.",
                    code=code,
                    urgent=True,
                )
            prose_only = se.get("prose_only_turns") or []
            if prose_only:
                turns = ", ".join(str(n) for n in prose_only)
                add(
                    "you",
                    f"{label}: the AI answered turn{'s' if len(prose_only) > 1 else ''} {turns} "
                    "in prose only, without its structured reply, so no claims or tensions "
                    "were recorded there — tell the study lead.",
                    code=code,
                )
            ended = se["session_state"] in ("post_session", "surveyed", "complete", "interrupted")
            if ended and not se.get("log"):
                add("you", f"{label}: fill in the session log.", code=code)
        if (view.get("release") or {}).get("state") == material_review.STATE_NOT_OPENED:
            add(
                "you",
                f"{code}: their review of their own material did not open by itself (they "
                "finished before reviews existed): press Open their review, and tell them it "
                "is on their page.",
                code=code,
            )
        window = view.get("window") or {}
        if window.get("closed"):
            add(
                "you",
                f"{code}: the window for session 2 has closed — tell the study lead.",
                code=code,
            )
    if judge_consent.required(con, study_id):
        judges = {j["id"]: j["display_name"] for j in pdb.list_judges(con)}
        waiting = sorted(
            {
                p["judge_actor_id"]
                for p in pdb.list_text_pairs_for_study(con, study_id)
                if judge_consent.standing(con, study_id, p["judge_actor_id"]) is None
                and not withdrawal.judge_withdrawn(con, study_id, p["judge_actor_id"])
            }
        )
        for judge_id in waiting:
            add(
                "judge",
                f"Judge {judges.get(judge_id) or judge_id} has not completed the judges' consent "
                "form — it is the first thing in their queue; their pairs open when it is in.",
            )
    checklist = coverage_checklist.current(con, study_id)
    if checklist is not None:
        judge_names = {j["id"]: j["display_name"] for j in pdb.list_judges(con)}
        live_pairs = [
            p
            for p in pdb.list_text_pairs_for_study(con, study_id)
            if not withdrawal.judge_withdrawn(con, study_id, p["judge_actor_id"])
            and not withdrawal.is_erased(con, p["participant_id"])
        ]
        all_rated = bool(live_pairs) and all(p["status"] == "completed" for p in live_pairs)
        if coverage_checklist.pass_opening(con, study_id) is None:
            if all_rated:
                add(
                    "you",
                    "Every judge has rated and ranked everything assigned. When no more pairs "
                    "will be assigned in this study, open the checklist pass (Judging tab): the "
                    "judges are shown the coverage checklist only then.",
                )
        else:
            # Only a judge whose queue is complete has the pass to do, and
            # only for pairs they can still see.
            pairs_of: dict[int, list[dict]] = {}
            for pair in live_pairs:
                pairs_of.setdefault(pair["judge_actor_id"], []).append(pair)
            left: dict[int, int] = {}
            for judge_id, pairs in pairs_of.items():
                if any(pair["status"] != "completed" for pair in pairs):
                    continue
                for pair in pairs:
                    for text_id in (pair["label_a_text_id"], pair["label_b_text_id"]):
                        a = pdb.find_text_assignment_for_pair_text(con, pair["id"], text_id)
                        if a and coverage_checklist.answered(con, a["id"], checklist) is None:
                            left[judge_id] = left.get(judge_id, 0) + 1
            for judge_id, count in sorted(left.items()):
                add(
                    "judge",
                    f"Judge {judge_names.get(judge_id) or judge_id} has {count} text"
                    f"{'' if count == 1 else 's'} still to do in the checklist pass.",
                )
    order = {"you": 0, "platform": 1, "participant": 2, "judge": 3}
    todo.sort(key=lambda item: (not item["urgent"], order[item["who"]]))
    return todo


@app.post("/api/admin/study/sessions/{session_id}/interrupt")
def admin_interrupt_session(session_id: int, actor: dict = Depends(auth.require_researcher)):
    """Close a session the participant abandoned (browser closed
    mid-task and never resumed). An open first session holds a
    participant's second link shut, so the researcher needs a way to
    end it. The session is marked `interrupted`, not deleted: everything
    captured up to that point stays in the export."""
    reg = get_registry()
    con = reg.platform_con()
    session = pdb.find_study_session(con, session_id)
    if session is None or not session.get("study_token"):
        raise HTTPException(404, "Study session not found")
    with reg.platform_lock:
        updated = pdb.advance_session_state(con, session_id, "interrupted")
        if updated is not None:
            # A clock left stopped ends with its session, so the record
            # says how long the pause was.
            paused = session_clock.close_running(con, session_id=session_id, actor_id=actor["id"])
            pdb.create_session_deviation(
                con,
                session_id=session_id,
                kind="interruption",
                note=f"closed as interrupted by a researcher while {session['state']}"
                + (" (the clock was paused)" if paused else ""),
                logged_by=actor["id"],
            )
    if updated is None:
        raise HTTPException(
            409, f"Session is already closed (state: {session['state']}) — nothing to interrupt"
        )
    logger.info(
        "Session interrupted by researcher: session=%d was_state=%s (by %d)",
        session_id,
        session["state"],
        actor["id"],
    )
    _open_review_if_due(_participant_of_session(con, session))
    return {"session_id": session_id, "state": updated["state"], "was_state": session["state"]}


class DeviationRequest(BaseModel):
    """Body for `POST /api/admin/study/sessions/{session_id}/deviations`."""

    kind: str
    note: str = ""
    minutes: int | None = None


@app.post("/api/admin/study/sessions/{session_id}/deviations")
def admin_log_deviation(
    session_id: int, req: DeviationRequest, actor: dict = Depends(auth.require_researcher)
):
    """Log a protocol deviation against a session, at the time
    (Registered Report §2.4): a technical failure, an interruption longer
    than the protocol allows, a session ended early, personal information
    typed into the application, foreknowledge of the topics, anything
    else — with its length in minutes where it has one. It goes in the
    roster and the export; it is never deleted."""
    reg = get_registry()
    con = reg.platform_con()
    session = pdb.find_study_session(con, session_id)
    if session is None or not session.get("study_token"):
        raise HTTPException(404, "Study session not found")
    _refuse_if_erased(con, session_id=session_id)
    try:
        with reg.platform_lock:
            record = pdb.create_session_deviation(
                con,
                session_id=session_id,
                kind=req.kind,
                note=req.note,
                minutes=req.minutes,
                logged_by=actor["id"],
            )
    except ValueError as e:
        raise HTTPException(400, {"user_message": str(e)}) from None
    logger.info(
        "Protocol deviation logged: session=%d kind=%s minutes=%s note=%r (by %d)",
        session_id,
        req.kind,
        record["minutes"],
        record["note"],
        actor["id"],
    )
    return record


@app.get("/api/admin/study/{study_id}/deviations")
def admin_list_deviations(study_id: str, actor: dict = Depends(auth.require_researcher)):
    con = get_registry().platform_con()
    return {
        "deviations": pdb.list_session_deviations(con, study_id=study_id),
        "kinds": list(pdb.DEVIATION_KINDS),
    }


# ── The task clock: pause, resume, time given back (session_clock.py) ──
#
# The session protocol: "Participant wants to pause — pause the clock;
# resume when they are ready; log the length of the pause", and after a
# failure that cost less than half the session, "continue and extend by
# the time lost". The administrator does both from the roster.


class ClockPauseRequest(BaseModel):
    """Body for `POST …/sessions/{id}/clock/pause`. The note is optional:
    a participant need not say why they want a break."""

    reason: str = ""


class ClockGiveBackRequest(BaseModel):
    """Body for `POST …/sessions/{id}/clock/give-back`."""

    minutes: int
    reason: str = ""
    kind: str = "technical_failure"


def _clock_call(fn, **kwargs):
    """Run a clock or session-log act under the platform lock and turn
    its refusals into the responses the page shows."""
    reg = get_registry()
    with reg.platform_lock:
        try:
            return fn(reg.platform_con(), **kwargs)
        except (session_clock.ClockError, session_log.LogError) as e:
            raise HTTPException(422, detail={"user_message": str(e)}) from None
        except session_clock.ClockConflict as e:
            raise HTTPException(409, detail={"status": e.code, "user_message": str(e)}) from None
        except LookupError as e:
            raise HTTPException(404, str(e)) from None


def _clock_view(session_id: int) -> dict:
    """What every clock route answers with: where the clock now stands."""
    con = get_registry().platform_con()
    session = pdb.find_study_session(con, session_id)
    return {"session_id": session_id, **_session_record_view(con, session)}


@app.post("/api/admin/study/sessions/{session_id}/clock/pause")
def admin_pause_session_clock(
    session_id: int, req: ClockPauseRequest, actor: dict = Depends(auth.require_researcher)
):
    """Stop a session's task clock. While it is stopped the task takes no
    turn and cannot be finished, and the time is never up."""
    _clock_call(
        session_clock.pause, session_id=session_id, actor_id=actor["id"], reason=req.reason
    )
    return _clock_view(session_id)


@app.post("/api/admin/study/sessions/{session_id}/clock/resume")
def admin_resume_session_clock(session_id: int, actor: dict = Depends(auth.require_researcher)):
    """Start the clock again; the pause's length is stored with it."""
    _clock_call(session_clock.resume, session_id=session_id, actor_id=actor["id"])
    return _clock_view(session_id)


@app.post("/api/admin/study/sessions/{session_id}/clock/give-back")
def admin_give_back_session_time(
    session_id: int, req: ClockGiveBackRequest, actor: dict = Depends(auth.require_researcher)
):
    """Give back time a failure or interruption cost — under half the
    task in all — and log it as a protocol deviation with its length and
    cause, in one act."""
    con = get_registry().platform_con()
    session = pdb.find_study_session(con, session_id)
    if session is None or not session.get("study_token"):
        raise HTTPException(404, "Study session not found")
    _clock_call(
        session_clock.give_back,
        session_id=session_id,
        actor_id=actor["id"],
        minutes=req.minutes,
        reason=req.reason,
        kind=req.kind,
        task_seconds=_task_limit_seconds(session),
    )
    return _clock_view(session_id)


# ── Consent (consent.py) ─────────────────────────────────────────────
#
# "Before the first session the participant completes an electronic
# consent form. No session takes place without it, and the completed form
# is stored with its version and date." The form is the study team's
# file; the participant completes it through a personal link, with no
# account and no session; the staff read it from the roster.


class ConsentFormRequest(BaseModel):
    """Body for `POST /api/admin/study/{id}/consent/form`: the file's text."""

    content: str


class ConsentLinkRequest(BaseModel):
    """Body for `POST …/participants/{pid}/consent/link`. A reason is
    needed to ask someone again who has already consented."""

    reason: str = ""


class ConsentGiveRequest(BaseModel):
    """Body for `POST /api/consent/{token}`: a yes or no per statement,
    and the typed name that stands for a signature."""

    answers: dict
    typed_name: str = ""


def _consent_required_for_staff(participant: dict) -> dict:
    return {
        "status": "consent_required",
        "user_message": f"{participant['participant_code']} has not completed the consent "
        "form. No consent, no session: send them their consent link, and schedule once the "
        "form is in.",
    }


def _consent_call(fn, **kwargs):
    """Run a consent act under the platform lock and turn its refusals
    into the responses the page shows."""
    reg = get_registry()
    with reg.platform_lock:
        try:
            return fn(reg.platform_con(), **kwargs)
        except consent.ConsentError as e:
            raise HTTPException(422, detail={"user_message": str(e)}) from None
        except consent.ConsentConflict as e:
            raise HTTPException(409, detail={"status": e.code, "user_message": str(e)}) from None
        except LookupError as e:
            raise HTTPException(404, str(e)) from None


def _consent_participant(study_id: str, participant_id: int) -> dict:
    participant = pdb.find_study_participant(get_registry().platform_con(), participant_id)
    if participant is None or participant["study_id"] != study_id:
        raise HTTPException(404, "Participant not found")
    return participant


def _session_material(base_id: str | None) -> dict | None:
    """What a session's own database holds that its participant reviews
    before release: the exchanges with the model, and the record of
    claims and tensions. Read only; None if the database is not there."""
    reg = get_registry()
    if not base_id or pdb.find_base(reg.platform_con(), base_id) is None:
        return None
    try:
        with reg.hold(base_id, transient=True) as handle:
            state = handle.state
            return {
                "conversation": state.get_conversation(),
                "record": {
                    "commitments": state.C,
                    "denials": state.D,
                    "implications": state.I,
                    "contested": state.contested_tensions,
                    "open": state.T,
                },
                # The move log: every state event, in order.
                "events": turn_log.list_state_events(state.base.con),
            }
    except Exception:
        logger.exception("Could not read a session's material: base=%s", base_id)
        return None


def _open_review_if_due(participant_id: int | None, *, actor_id: int | None = None):
    """Open a participant's review of their own material if it is due
    (material_review.py) — called where a session ends and where a consent
    is given. It never raises: a fault here must not cost the end of a
    session or a consent."""
    if participant_id is None:
        return None
    reg = get_registry()
    try:
        with reg.platform_lock:
            con = reg.platform_con()
            participant = pdb.find_study_participant(con, participant_id)
            if participant is None:
                return None
            return material_review.ensure_open(con, participant, actor_id=actor_id)
    except Exception:
        logger.exception("Could not open the material review: participant_id=%s", participant_id)
        return None


def _participant_of_session(con, session: dict | None) -> int | None:
    token = pdb.find_participant_token(con, (session or {}).get("study_token") or "") or {}
    return token.get("participant_id")


def _participant_material(token: str) -> tuple[dict, list[dict]]:
    """The participant behind a page link, and their material in items —
    only once their review exists; before that there is nothing to show."""
    con = get_registry().platform_con()
    try:
        participant = participant_page.participant_for(con, token)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    state = material_review.state_of(con, participant)
    if state not in (material_review.STATE_OPEN, material_review.STATE_CLOSED):
        return participant, []
    return participant, material_review.build_items(con, participant, load_base=_session_material)


@app.get("/api/participant/{token}/material")
def participant_material(token: str):
    """Public — a participant's own material for review before release:
    their texts, their exchanges with the model and the record of their
    claims and tensions, in passages, with what they have asked for so
    far. Empty until their review has opened."""
    participant, items = _participant_material(token)
    return material_review.page_view(get_registry().platform_con(), participant, items)


class MaterialChoicesRequest(BaseModel):
    """Body for a participant's review: items to withhold, passages to
    remove (item key → positions), and whether they have finished."""

    withheld: list = []
    removed: dict = {}
    finished: bool = False


@app.post("/api/participant/{token}/material")
def participant_material_submit(token: str, req: MaterialChoicesRequest):
    """Public — a participant saves what they want withheld or removed.
    Every save is kept; the newest counts; changes stop when the 14 days
    are over."""
    participant, items = _participant_material(token)
    reg = get_registry()
    with reg.platform_lock:
        try:
            material_review.submit(
                reg.platform_con(),
                participant,
                items,
                {"withheld": req.withheld, "removed": req.removed, "finished": req.finished},
            )
        except material_review.ReviewError as e:
            raise HTTPException(422, detail={"user_message": str(e)}) from None
        except material_review.ReviewConflict as e:
            raise HTTPException(409, detail={"status": e.code, "user_message": str(e)}) from None
    return material_review.page_view(reg.platform_con(), participant, items)


@app.post("/api/admin/study/{study_id}/participants/{participant_id}/review/open")
def admin_open_material_review(
    study_id: str, participant_id: int, actor: dict = Depends(auth.require_researcher)
):
    """Open a participant's review of their own material when the
    platform could not do it by itself at the end of their last session
    (someone who finished before reviews existed). Nothing happens if it
    is not due, or is open already."""
    participant = _consent_participant(study_id, participant_id)
    _open_review_if_due(participant_id, actor_id=actor["id"])
    return _participant_view(get_registry().platform_con(), participant)


@app.get("/api/participant/{token}")
def participant_page_view(token: str):
    """Public — a participant's own page, reached by their one personal
    link: the consent form or their copy of it, and each of their
    sessions with whether it is open. No account, no session; never the
    topic, the condition, their name or their code."""
    return _consent_call(participant_page.view, token=token)


@app.post("/api/participant/{token}/consent")
def participant_page_consent(token: str, req: ConsentGiveRequest):
    """Public — a participant submits the consent form on their page."""
    con = get_registry().platform_con()
    try:
        participant = participant_page.participant_for(con, token)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    if withdrawal.is_withdrawn(con, participant["id"]):
        raise HTTPException(
            409,
            {
                "status": "withdrawn",
                "user_message": "You have withdrawn from this study, so there is nothing to "
                "complete here. Please write to the study team if that is not right.",
            },
        )
    _consent_call(
        consent.give_for_participant,
        participant=participant,
        answers=req.answers,
        typed_name=req.typed_name,
    )
    _open_review_if_due(participant["id"])  # consent given after their sessions were over
    return _consent_call(participant_page.view, token=token)


@app.post("/api/admin/study/{study_id}/participants/{participant_id}/page")
def admin_make_participant_page(
    study_id: str, participant_id: int, actor: dict = Depends(auth.require_researcher)
):
    """Make a participant's personal link if they have none (someone
    enrolled before participants had pages). Asked again, it changes
    nothing: a page keeps its address."""
    participant = _consent_participant(study_id, participant_id)
    reg = get_registry()
    with reg.platform_lock:
        participant_page.ensure(reg.platform_con(), participant=participant, actor_id=actor["id"])
    return _participant_view(reg.platform_con(), participant)


@app.get("/api/consent/{token}")
def consent_page(token: str):
    """Public — reached by a participant's personal consent link. The
    form to complete, or, once completed, what was agreed (their copy).
    It needs no account and sets no session."""
    return _consent_call(consent.public_view, token=token)


@app.post("/api/consent/{token}")
def consent_give(token: str, req: ConsentGiveRequest):
    """Public — a participant submits their completed consent form."""
    record = _consent_call(
        consent.give, token=token, answers=req.answers, typed_name=req.typed_name
    )
    _open_review_if_due((record or {}).get("participant_id"))
    return _consent_call(consent.public_view, token=token)


@app.get("/api/admin/study/{study_id}/consent")
def admin_get_consent(study_id: str, actor: dict = Depends(auth.require_researcher)):
    """The study's consent form, and how many participants have given
    consent. A study without a form is not gated on consent."""
    con = get_registry().platform_con()
    if pdb.find_study_config(con, study_id) is None:
        raise HTTPException(404, "Study not found")
    return _consent_summary(con, study_id)


def _consent_summary(con, study_id: str) -> dict:
    """The participants' form with its count, and the judges' form (None
    if the study has none) with its own."""
    return {**consent.summary(con, study_id), "judge_form": judge_consent.summary(con, study_id)}


@app.post("/api/admin/study/{study_id}/consent/form")
def admin_upload_consent_form(
    study_id: str, req: ConsentFormRequest, actor: dict = Depends(auth.require_researcher)
):
    """Upload a consent form for the study (the file's text) — the
    participants', or, if the file says `"audience": "judge"`, the
    judges'. In the audit log. From then on the study's sessions (or its
    judging) are gated on consent."""
    _consent_call(
        consent.upload_form, study_id=study_id, content=req.content, actor_id=actor["id"]
    )
    return _consent_summary(get_registry().platform_con(), study_id)


def _refuse_if_erased(con, *, session_id: int | None = None, participant_id: int | None = None):
    """Nothing new is recorded about someone whose data was erased at
    their request — a deviation, a session log or a transcript added
    afterwards would put back what they asked to have removed."""
    if participant_id is None and session_id is not None:
        session = pdb.find_study_session(con, session_id) or {}
        token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
        participant_id = token.get("participant_id")
    if withdrawal.is_erased(con, participant_id):
        raise HTTPException(
            409,
            detail={
                "status": "erased",
                "user_message": "This participant's data was erased at their request: nothing "
                "more is recorded about them.",
            },
        )


class ProtocolLogRequest(BaseModel):
    """Body for an entry in the study's protocol log: what kind of thing
    it is, the participant's code if one is concerned, the day it
    happened (today if left out) and what happened."""

    kind: str
    participant_code: str = ""
    happened_on: str | None = None
    note: str = ""


@app.get("/api/admin/study/{study_id}/protocol-log")
def admin_protocol_log(study_id: str, actor: dict = Depends(auth.require_researcher)):
    """The study's one log, as the data management plan describes it:
    every session's deviations, every withdrawal, and the entries made
    here — deviations not tied to a session, and data requests."""
    con = get_registry().platform_con()
    if pdb.find_study_config(con, study_id) is None:
        raise HTTPException(404, "Study not found")
    return {
        "log": study_log.combined(con, study_id),
        "kinds": study_log.KINDS,
        "note_min_chars": study_log.NOTE_MIN_CHARS,
    }


@app.post("/api/admin/study/{study_id}/protocol-log")
def admin_protocol_log_add(
    study_id: str, req: ProtocolLogRequest, actor: dict = Depends(auth.require_researcher)
):
    """Add an entry to the study's protocol log. It is never edited or
    deleted afterwards."""
    reg = get_registry()
    with reg.platform_lock:
        try:
            study_log.record(
                reg.platform_con(),
                study_id=study_id,
                actor=actor,
                kind=req.kind,
                participant_code=req.participant_code,
                happened_on=req.happened_on,
                note=req.note,
            )
        except study_log.LogError as e:
            raise HTTPException(422, detail={"user_message": str(e)}) from None
        except LookupError as e:
            raise HTTPException(404, str(e)) from None
    return {"log": study_log.combined(reg.platform_con(), study_id)}


class WithdrawalRequest(BaseModel):
    """Body for recording a withdrawal: whether the data is `kept` or
    `erased`, the day the person asked (today if left out), an optional
    note, and — for an erasure — `confirm`: the participant's code (or
    the judge's name) typed out."""

    data: str
    asked_on: str | None = None
    note: str = ""
    confirm: str = ""


def _withdrawal_checked(req: WithdrawalRequest, actor: dict, *, expected: str):
    """Validate a withdrawal request. An erasure is an administrator's
    act and needs its target typed out."""
    try:
        data, asked_on, note = withdrawal.validate(req.data, req.asked_on, req.note)
    except withdrawal.WithdrawalError as e:
        raise HTTPException(422, detail={"user_message": str(e)}) from None
    if data == withdrawal.DATA_ERASED:
        if actor.get("kind") != "admin":
            raise HTTPException(
                403,
                detail={
                    "user_message": "Erasing someone's data is an administrator's act. You "
                    "can record that they have stopped, with their data kept."
                },
            )
        if req.confirm.strip() != expected:
            raise HTTPException(
                422,
                detail={
                    "user_message": f"To erase, type {expected!r} exactly: this cannot be undone."
                },
            )
    return data, asked_on, note


def _already_withdrawn(state: dict | None, data: str) -> bool:
    """Nothing left to record: they have withdrawn, and the act asked
    for would not go further than the one on record."""
    return (
        state is not None
        and state["complete"]
        and (data == withdrawal.DATA_KEPT or state["data"] == withdrawal.DATA_ERASED)
    )


def _erasure_report(con, study_id: str) -> dict:
    """What an erasure leaves for people to do: copies of exports already
    downloaded, and the backups, which the application cannot reach."""
    retention = backup_mod.policy().retention_days
    return {
        "promised_days": withdrawal.PROMISED_DAYS,
        "backup_retention_days": retention,
        "backups_keep_the_promise": 0 < retention <= withdrawal.PROMISED_DAYS,
        "export_downloads": withdrawal.export_downloads(con, study_id),
    }


def _remove_stored_exports(study_id: str) -> int:
    """Delete the study's export archives held on the server (and their
    names keys): they were made before an erasure and still hold what
    was erased. A new export is one press."""
    removed = 0
    directory = _exports_dir()
    for entry in _study_exports(study_id):
        for name in (entry["name"], entry["pseudonym_file"]):
            if name and os.path.isfile(os.path.join(directory, name)):
                os.remove(os.path.join(directory, name))
        removed += 1
    # ... and any open release built before: it held their material too.
    for entry in _study_releases(study_id):
        os.remove(os.path.join(directory, entry["name"]))
        removed += 1
    if removed:
        logger.warning(
            "Stored exports removed after an erasure: study=%s archives=%d", study_id, removed
        )
    return removed


@app.get("/api/admin/study/{study_id}/withdrawals")
def admin_list_withdrawals(study_id: str, actor: dict = Depends(auth.require_researcher)):
    """The study's withdrawals — its log — with what an erasure leaves
    for people to do."""
    con = get_registry().platform_con()
    if pdb.find_study_config(con, study_id) is None:
        raise HTTPException(404, "Study not found")
    return {"withdrawals": withdrawal.log_view(con, study_id), **_erasure_report(con, study_id)}


@app.post("/api/admin/study/{study_id}/participants/{participant_id}/withdraw")
def admin_withdraw_participant(
    study_id: str,
    participant_id: int,
    req: WithdrawalRequest,
    actor: dict = Depends(auth.require_researcher),
):
    """Record that a participant has withdrawn. `kept`: a session under
    way is closed, links not yet opened are voided, nothing more can be
    scheduled; what was collected stays. `erased` (an administrator,
    with the code typed out): all of that, and then their sessions,
    texts and records are removed — the one place a study's records are
    deleted through the application. Logged either way."""
    participant = _consent_participant(study_id, participant_id)
    data, asked_on, note = _withdrawal_checked(
        req, actor, expected=participant["participant_code"]
    )
    reg = get_registry()
    con = reg.platform_con()
    state = withdrawal.participant_state(con, participant_id)
    if _already_withdrawn(state, data):
        raise HTTPException(
            409,
            detail={
                "status": "already_withdrawn",
                "user_message": f"{participant['participant_code']} has already withdrawn"
                + (
                    " and their data has been erased."
                    if state["data"] == withdrawal.DATA_ERASED
                    else ", with their data kept. To erase it, choose erase."
                ),
            },
        )
    resuming = state is not None and not state["complete"]
    with reg.platform_lock:
        stopped = withdrawal.stop_participant(con, participant, actor_id=actor["id"])
        withdrawal_id = (
            state["id"]
            if resuming
            else withdrawal.open_record(
                con,
                study_id=study_id,
                subject=withdrawal.SUBJECT_PARTICIPANT,
                participant=participant,
                data=data,
                asked_on=asked_on,
                note=note,
                actor=actor,
            )
        )
    if data == withdrawal.DATA_ERASED or resuming:
        # The per-session databases: the dialogues, drafts and capture
        # logs. Then the platform's rows; then the archives made before.
        databases = 0
        for owner_id in withdrawal.session_actor_ids(con, participant):
            for base in pdb.list_bases_for_actor(con, owner_id):
                databases += bool(_delete_base(base["id"]))
        with reg.platform_lock:
            removed = withdrawal.erase_participant_rows(con, participant, actor_id=actor["id"])
        removed.update(
            {
                "session_databases": databases,
                "stored_exports": _remove_stored_exports(study_id),
                **stopped,
            }
        )
        with reg.platform_lock:
            withdrawal.finish(con, withdrawal_id, removed)
    fresh = pdb.find_study_participant(con, participant_id)
    return {"participant": _participant_view(con, fresh), **_erasure_report(con, study_id)}


@app.post("/api/admin/study/{study_id}/judges/{judge_actor_id}/withdraw")
def admin_withdraw_judge(
    study_id: str,
    judge_actor_id: int,
    req: WithdrawalRequest,
    actor: dict = Depends(auth.require_researcher),
):
    """Record that a judge has withdrawn from a study. `kept`: their
    queue in the study closes and nothing more is assigned; what they
    rated stays. `erased` (an administrator, with the judge's name typed
    out): their ratings, justifications, rankings and guesses in the
    study are removed, with their assignments."""
    reg = get_registry()
    con = reg.platform_con()
    judge = pdb.find_actor_by_id(con, judge_actor_id)
    if judge is None or judge.get("kind") != "judge":
        raise HTTPException(404, "Judge not found")
    if pdb.find_study_config(con, study_id) is None:
        raise HTTPException(404, "Study not found")
    data, asked_on, note = _withdrawal_checked(
        req, actor, expected=judge.get("display_name") or str(judge_actor_id)
    )
    state = withdrawal.judge_state(con, study_id, judge_actor_id)
    if _already_withdrawn(state, data):
        raise HTTPException(
            409,
            detail={
                "status": "already_withdrawn",
                "user_message": "This judge has already withdrawn from the study"
                + (
                    " and their ratings have been erased."
                    if state["data"] == withdrawal.DATA_ERASED
                    else ", with their ratings kept. To erase them, choose erase."
                ),
            },
        )
    resuming = state is not None and not state["complete"]
    erasing = data == withdrawal.DATA_ERASED or resuming
    removed: dict = {}
    with reg.platform_lock:
        withdrawal_id = (
            state["id"]
            if resuming
            else withdrawal.open_record(
                con,
                study_id=study_id,
                subject=withdrawal.SUBJECT_JUDGE,
                judge_actor_id=judge_actor_id,
                data=data,
                asked_on=asked_on,
                note=note,
                actor=actor,
            )
        )
        if erasing:
            removed = withdrawal.erase_judge_rows(con, study_id, judge_actor_id)
    if erasing:
        removed["stored_exports"] = _remove_stored_exports(study_id)
        with reg.platform_lock:
            withdrawal.finish(con, withdrawal_id, removed)
    return {"withdrawals": withdrawal.log_view(con, study_id), **_erasure_report(con, study_id)}


class JudgeConsentAgainRequest(BaseModel):
    """Body for asking a judge to consent again: why."""

    reason: str = ""


def _judge_in_study(study_id: str, judge_actor_id: int) -> dict:
    con = get_registry().platform_con()
    judge = pdb.find_actor_by_id(con, judge_actor_id)
    has_work = any(
        p["judge_actor_id"] == judge_actor_id for p in pdb.list_text_pairs_for_study(con, study_id)
    )
    if judge is None or not has_work:
        raise HTTPException(404, "Judge not found in this study")
    return judge


def _judge_consent_overview(con, judge_actor_id: int) -> dict:
    """A judge's consent forms — less those of a study they have
    withdrawn from, where there is nothing left to ask."""
    studies = {p["study_id"] for p in pdb.list_text_pairs_for_judge(con, judge_actor_id)}
    gone = {s for s in studies if withdrawal.judge_withdrawn(con, s, judge_actor_id)}
    return judge_consent.overview(con, judge_actor_id, skip_studies=gone)


@app.get("/api/judge/consent")
def judge_consent_overview(actor: dict = Depends(auth.require_judge)):
    """The judge's own consent forms: those still to complete — one per
    study they have work in that asks for one — and their copies of the
    ones completed."""
    return _judge_consent_overview(get_registry().platform_con(), actor["id"])


@app.post("/api/judge/consent/{form_id}")
def judge_consent_give(
    form_id: int, req: ConsentGiveRequest, actor: dict = Depends(auth.require_judge)
):
    """A judge submits the judges' consent form. Their pairs in that
    study open from then on."""
    _consent_call(
        judge_consent.give,
        judge=actor,
        form_id=form_id,
        answers=req.answers,
        typed_name=req.typed_name,
    )
    return _judge_consent_overview(get_registry().platform_con(), actor["id"])


@app.get("/api/admin/study/{study_id}/judges/{judge_actor_id}/consent")
def admin_judge_consent(
    study_id: str, judge_actor_id: int, actor: dict = Depends(auth.require_researcher)
):
    """A judge's completed consent form in a study, statement by
    statement, with every earlier time they consented."""
    _judge_in_study(study_id, judge_actor_id)
    return judge_consent.detail(get_registry().platform_con(), study_id, judge_actor_id)


@app.post("/api/admin/study/{study_id}/judges/{judge_actor_id}/consent/ask-again")
def admin_judge_consent_again(
    study_id: str,
    judge_actor_id: int,
    req: JudgeConsentAgainRequest,
    actor: dict = Depends(auth.require_researcher),
):
    """Ask a judge to consent again (with a reason): their consent is set
    aside — and kept — and their pairs in this study shut until they
    complete the form again."""
    _judge_in_study(study_id, judge_actor_id)
    _consent_call(
        judge_consent.set_aside,
        study_id=study_id,
        judge_actor_id=judge_actor_id,
        actor_id=actor["id"],
        reason=req.reason,
    )
    return judge_consent.detail(get_registry().platform_con(), study_id, judge_actor_id)


@app.post("/api/admin/study/{study_id}/participants/{participant_id}/consent/link")
def admin_issue_consent_link(
    study_id: str,
    participant_id: int,
    req: ConsentLinkRequest,
    actor: dict = Depends(auth.require_researcher),
):
    """Make a participant's consent link — or, for someone who has
    consented, ask again (with a reason): their consent is set aside
    until they complete the form again."""
    participant = _consent_participant(study_id, participant_id)
    _consent_call(
        consent.issue_link, participant=participant, actor_id=actor["id"], reason=req.reason
    )
    return _participant_view(get_registry().platform_con(), participant)


@app.get("/api/admin/study/{study_id}/participants/{participant_id}/consent")
def admin_get_consent_record(
    study_id: str, participant_id: int, actor: dict = Depends(auth.require_researcher)
):
    """A participant's completed consent form, statement by statement —
    what the session protocol has the administrator confirm before a
    first session — and every time they were asked."""
    participant = _consent_participant(study_id, participant_id)
    return consent.detail(get_registry().platform_con(), participant)


@app.post("/api/admin/study/{study_id}/participants/{participant_id}/consent/researcher-statement")
def admin_make_researcher_statement(
    study_id: str, participant_id: int, actor: dict = Depends(auth.require_researcher)
):
    """Add the researcher's statement to a participant's consent, under
    the name of whoever is signed in."""
    participant = _consent_participant(study_id, participant_id)
    _consent_call(consent.researcher_statement, participant=participant, actor=actor)
    return consent.detail(get_registry().platform_con(), participant)


# ── The designated model and the probe set ───────────────────────────
#
# The study's model-stability rules (designated_model.py, drift_probe.py):
# one fixed identifier per study; "check in the application that the
# designated model identifier is active, and that the pre-block probe run
# was completed"; and the application reports a different identifier
# when the provider gives one.


class DesignateModelRequest(BaseModel):
    """Body for `PUT /api/admin/study/{id}/model`. A change needs a reason."""

    model: str
    reason: str = ""


class ProbeSetRequest(BaseModel):
    """Body for `POST /api/admin/study/{id}/probe/set`: the file's text."""

    content: str


class ProbeRunRequest(BaseModel):
    """Body for `POST /api/admin/study/{id}/probe/runs`."""

    purpose: str = "block"
    block: int | None = None
    # For a baseline: how many runs to make, one after another.
    count: int = 1


def _model_call(fn, **kwargs):
    """Run a designated-model or probe act under the platform lock and
    turn its refusals into the responses the page shows."""
    reg = get_registry()
    with reg.platform_lock:
        try:
            return fn(reg.platform_con(), **kwargs)
        except (designated_model.ModelError, drift_probe.ProbeError) as e:
            raise HTTPException(422, detail={"user_message": str(e)}) from None
        except (designated_model.ModelConflict, drift_probe.ProbeConflict) as e:
            raise HTTPException(409, detail={"status": e.code, "user_message": str(e)}) from None
        except LookupError as e:
            raise HTTPException(404, str(e)) from None


def _model_view(study_id: str) -> dict:
    con = get_registry().platform_con()
    if pdb.find_study_config(con, study_id) is None:
        raise HTTPException(404, "Study not found")
    return {
        **designated_model.status(con, study_id, configured=opponent.model),
        "history": designated_model.describe_history(con, study_id),
        "reason_min_chars": designated_model.REASON_MIN_CHARS,
    }


@app.get("/api/admin/study/{study_id}/model")
def admin_get_designated_model(study_id: str, actor: dict = Depends(auth.require_researcher)):
    """The study's designated model and whether it is active: designated,
    the application set to it, and the provider — asked since — reporting
    it. With the sentence the Study tab shows."""
    return _model_view(study_id)


@app.put("/api/admin/study/{study_id}/model")
def admin_designate_model(
    study_id: str, req: DesignateModelRequest, actor: dict = Depends(auth.require_researcher)
):
    """Name the model the study runs on. Changing it afterwards is a
    documented protocol event and needs a reason."""
    _model_call(
        designated_model.designate,
        study_id=study_id,
        model=req.model,
        actor_id=actor["id"],
        reason=req.reason,
    )
    return _model_view(study_id)


@app.post("/api/admin/study/{study_id}/model/check")
async def admin_check_designated_model(
    study_id: str, actor: dict = Depends(auth.require_researcher)
):
    """Ask the provider which model is answering, with one minimal call
    under the application's current setting, and record the answer."""
    reg = get_registry()
    con = reg.platform_con()
    if pdb.find_study_config(con, study_id) is None:
        raise HTTPException(404, "Study not found")
    if designated_model.current(con, study_id) is None:
        raise HTTPException(
            409,
            detail={
                "status": "not_designated",
                "user_message": "This study has no designated model yet.",
            },
        )
    requested = opponent.model
    result = await opponent.async_which_model(actor_id=actor["id"])
    check = _model_call(
        designated_model.record_check,
        study_id=study_id,
        actor_id=actor["id"],
        requested=requested,
        reported=result.response_model,
        ok=result.ok,
        error=result.error_message or "",
        request_id=result.request_id,
    )
    return {
        **_model_view(study_id),
        "check": {
            "outcome": check["outcome"],
            "requested": check["model_requested"],
            "reported": check["model_reported"],
            "error": check["error"],
        },
    }


@app.get("/api/admin/study/{study_id}/probe")
def admin_get_probe(study_id: str, actor: dict = Depends(auth.require_researcher)):
    """The study's probe set, its baseline and its runs — which blocks
    have had their pre-block run, the two rates, and any drift flag."""
    reg = get_registry()
    if pdb.find_study_config(reg.platform_con(), study_id) is None:
        raise HTTPException(404, "Study not found")
    with reg.platform_lock:
        return drift_probe.panel(reg.platform_con(), study_id)


@app.post("/api/admin/study/{study_id}/probe/set")
def admin_upload_probe_set(
    study_id: str, req: ProbeSetRequest, actor: dict = Depends(auth.require_researcher)
):
    """Upload the study's probe set (the file's text). In the audit log."""
    _model_call(
        drift_probe.upload_set, study_id=study_id, content=req.content, actor_id=actor["id"]
    )
    return admin_get_probe(study_id, actor)


@app.post("/api/admin/study/{study_id}/probe/runs")
async def admin_start_probe_run(
    study_id: str,
    req: ProbeRunRequest,
    background: BackgroundTasks,
    actor: dict = Depends(auth.require_researcher),
):
    """Start a run of the probe set: a baseline run, the run before an
    allocation block, or an extra one. It answers at once with the run as
    `running`; the items are asked after the response has gone, and the
    Study tab reads the run again until it has finished."""
    if req.count < 1 or req.count > 50 or (req.count > 1 and req.purpose != "baseline"):
        raise HTTPException(
            422,
            detail={"user_message": "Only a baseline is made as a series, of 1 to 50 runs."},
        )
    run = _model_call(
        drift_probe.start_run,
        study_id=study_id,
        purpose=req.purpose,
        block=req.block,
        actor_id=actor["id"],
        configured=opponent.model,
        temperature=opponent.temperature,
        prompt=opponent._prompt_identity("elenchus"),
        elenchus_version=elenchus_version,
    )
    if req.count > 1:
        background.add_task(_probe_series, run["id"], study_id, req.count - 1, actor["id"])
    else:
        background.add_task(drift_probe.execute, run["id"], opponent=opponent, reg=get_registry())
    return {"run": drift_probe.describe_run(run), "series": req.count}


@app.get("/api/admin/study/{study_id}/probe/runs/{run_id}")
def admin_get_probe_run(
    study_id: str, run_id: int, actor: dict = Depends(auth.require_researcher)
):
    """One run with what each commitment set returned."""
    con = get_registry().platform_con()
    run = drift_probe.find_run(con, run_id)
    if run is None or run["study_id"] != study_id:
        raise HTTPException(404, "Probe run not found")
    return {
        "run": drift_probe.describe_run(run),
        "results": [
            {k: v for k, v in r.items() if k not in ("id", "run_id", "at_utc")}
            for r in drift_probe.results(con, run_id)
        ],
    }


# ── The administrator's session log (session_log.py) ─────────────────


class SessionLogRequest(BaseModel):
    """Body for `POST …/sessions/{id}/log`: the two things the protocol's
    log sheet asks of the administrator. `consent_confirmed` has no
    default — it must be answered, yes or no."""

    consent_confirmed: bool | None = None
    remarks: str = ""


def _session_sheet(session_id: int) -> dict:
    con = get_registry().platform_con()
    session = pdb.find_study_session(con, session_id)
    if session is None or not session.get("study_token"):
        raise HTTPException(404, "Study session not found")
    return session_log.sheet(
        con,
        session_id,
        model_configured=opponent.model,
        task_minutes=_task_limit_seconds(session) // 60,
    )


@app.get("/api/admin/study/sessions/{session_id}/log")
def admin_get_session_log(session_id: int, actor: dict = Depends(auth.require_researcher)):
    """The protocol's log sheet for a session — what the application
    recorded (times, sequence, the model, pauses, deviations, when the
    text went in, the questionnaires) and the administrator's entry."""
    return _session_sheet(session_id)


@app.post("/api/admin/study/sessions/{session_id}/log")
def admin_save_session_log(
    session_id: int, req: SessionLogRequest, actor: dict = Depends(auth.require_researcher)
):
    """Save the administrator's log for a session: whether consent was
    confirmed aloud, and anything the participant said. Every submission
    is kept; the newest is the session's log."""
    _refuse_if_erased(get_registry().platform_con(), session_id=session_id)
    _clock_call(
        session_log.record,
        session_id=session_id,
        actor=actor,
        consent_confirmed=req.consent_confirmed,
        remarks=req.remarks,
        model_configured=opponent.model,
    )
    return _session_sheet(session_id)


def _second_session_message(gate: dict) -> str:
    if gate["reason"] == "first_not_started":
        return (
            "This is the link for your second session. Please do your first session "
            "first — use the other link you were sent."
        )
    if gate["reason"] == "first_still_open":
        return (
            "Your first session is still open. Please finish it (use your first link), "
            "or contact the researcher."
        )
    # `opens_at` is an aware UTC datetime. The page re-renders this in
    # the participant's own time zone (it gets the ISO instant alongside);
    # this wording is the fallback, and it says UTC because it is.
    when = gate["opens_at"].strftime("%A %d %B at %H:%M UTC")
    return (
        f"Your second session isn't open yet — the two sessions are kept apart. "
        f"This link will work from {when}."
    )


@app.post("/api/study/{token}")
def consume_participant_token(token: str, response: Response):
    """Public endpoint — the participant clicks the emailed link and
    this trades the token for a session cookie tied to the underlying
    participant actor.

    First click consumes the token (`scheduled` → `active`) and opens a
    `sessions` row in the `briefing` state — the participant's lifecycle
    anchor. The `GET /api/study/session` route reads from it, `advance`
    writes to it.

    The same link doubles as a **resume link**: clicking it again while
    the participant still has a live (non-terminal) session re-issues a
    session cookie and routes them back to their current state — that's
    how they get back in from a new device or after losing the cookie,
    since the passwordless model has no other re-entry path. Only a
    terminal session (complete/expired/interrupted), a voided/expired
    token, or being outside the scheduled window returns 410 Gone (with a
    structured body so the frontend renders one message).
    """
    reg = get_registry()
    # An enrolled participant's second link stays shut until their first
    # session has ended and the study's minimum gap has passed. Checked
    # before consuming, and only for a link that hasn't been used yet —
    # resuming a second session already under way is never blocked.
    pending = pdb.find_participant_token(reg.platform_con(), token)
    if pending is not None and pending["status"] == "scheduled":
        # No consent, no session (consent.py): a session link is not
        # opened for the first time until the participant's consent form
        # is in. Never checked on a resume, and never for a hand-issued
        # link, which has no participant behind it.
        if consent.missing(reg.platform_con(), pending["study_id"], pending["participant_id"]):
            logger.info(
                "Session link held for consent: study=%s participant_id=%s period=%s",
                pending["study_id"],
                pending["participant_id"],
                pending["period"],
            )
            raise HTTPException(
                status_code=409,
                detail={
                    "status": "consent_required",
                    "user_message": "Before this session can start, the study needs your "
                    "consent form. Please complete it on your study page — the personal link "
                    "the study team sent you — or write to them, and then open this link again.",
                },
            )
        gate = pdb.second_session_gate(reg.platform_con(), pending)
        if gate is not None:
            logger.info(
                "Second-session link held: study=%s participant_id=%s reason=%s opens_at=%s",
                pending["study_id"],
                pending["participant_id"],
                gate["reason"],
                gate.get("opens_at"),
            )
            raise HTTPException(
                status_code=409,
                detail={
                    "status": "not_yet",
                    "reason": gate["reason"],
                    "opens_at": gate["opens_at"].isoformat() if gate.get("opens_at") else None,
                    "user_message": _second_session_message(gate),
                },
            )
    with reg.platform_lock:
        consumed = pdb.consume_participant_token(reg.platform_con(), token)
    if consumed is None:
        existing = pdb.find_participant_token(reg.platform_con(), token)
        if existing is None:
            raise HTTPException(404, "Token not found")
        # ── Resume ──────────────────────────────────────────────────
        # A token that's already been consumed (`active`) whose
        # participant still has a live (non-terminal) session is a
        # *resume*, not an error: the same link doubles as a resume link.
        # This is how a participant gets back in from a new device, or
        # after losing the cookie — the passwordless model has no other
        # re-entry path. Re-issue a session cookie and route them back to
        # their current state without creating a new session. (Voided /
        # expired tokens, and consumed tokens whose session has reached a
        # terminal state, fall through to 410.)
        if existing["status"] == "active":
            live = pdb.find_live_session_for_actor(reg.platform_con(), existing["actor_id"])
            if live is not None:
                session_token = auth.create_session(
                    existing["actor_id"], method="study_link_resume"
                )
                _set_session_cookie(response, session_token)
                logger.info(
                    "Participant token resumed: study=%s condition=%s actor=%d session_id=%d state=%s",
                    existing["study_id"],
                    existing["condition"],
                    existing["actor_id"],
                    live["id"],
                    live["state"],
                )
                return {
                    "study_id": existing["study_id"],
                    "condition": existing["condition"],
                    "actor_id": existing["actor_id"],
                    "session_id": live["id"],
                    "state": live["state"],
                    "resumed": True,
                }
        # Token exists but isn't resumable — used up (session terminal),
        # voided, expired, or outside its scheduled window. Structured
        # detail so the frontend renders one message.
        raise HTTPException(
            status_code=410,
            detail={
                "status": existing["status"],
                "user_message": _participant_token_message(existing),
            },
        )

    # Open the participant's lifecycle session in the briefing state
    # in the same lock-held transaction so a crash between the two
    # writes can't leave a consumed-but-stateless token.
    with reg.platform_lock:
        session_id = pdb.create_study_session(
            reg.platform_con(),
            actor_id=consumed["actor_id"],
            study_token=token,
            condition=consumed["condition"],
            initial_state="briefing",
        )
        # Link the token row back to its session so the researcher
        # dashboard can join tokens → sessions → reports.
        pdb.set_token_session(reg.platform_con(), token, session_id)
        # A study with a designated model, opened while the application
        # is set to another: say so before anything is sent.
        designated_model.warn_if_not_set(
            reg.platform_con(), consumed["study_id"], configured=opponent.model
        )

    # Issue a session cookie for the participant actor. Same shape
    # as the regular login flow.
    session_token = auth.create_session(consumed["actor_id"], method="study_link")
    _set_session_cookie(response, session_token)
    logger.info(
        "Participant token consumed: study=%s condition=%s actor=%d session_id=%d",
        consumed["study_id"],
        consumed["condition"],
        consumed["actor_id"],
        session_id,
    )
    return {
        "study_id": consumed["study_id"],
        "condition": consumed["condition"],
        "actor_id": consumed["actor_id"],
        "session_id": session_id,
        "state": "briefing",
    }


# ─── Phase D/9: per-study data export ────────────────────────────


@app.post("/api/admin/study/{study_id}/export")
def admin_export_study(
    study_id: str,
    actor: dict = Depends(auth.require_researcher),
):
    """Build the analysis-ready archive for one study. Returns the
    archive path, the (separately held) pseudonym-map path, and the
    per-session outcome list. Individual session failures are
    reported, not fatal.

    The archive lands under `{data_dir}/exports/` on the server; the
    researcher retrieves it out-of-band (scp, sftp) — streaming a
    multi-hundred-MB tar through the API isn't worth the complexity
    at pilot scale."""
    from . import study_export

    sessions = pdb.list_sessions_for_study(get_registry().platform_con(), study_id)
    if not sessions:
        raise HTTPException(404, f"No sessions found for study {study_id!r}")

    result = study_export.export_study(study_id, exported_by=actor["id"])
    logger.info(
        "Study export: study=%s archive=%s exported=%d failed=%d (by actor %d)",
        study_id,
        result["archive"],
        len(result["sessions_exported"]),
        len(result["sessions_failed"]),
        actor["id"],
    )
    return result


# ── Downloading exports ──
#
# An export lands in `{data_dir}/exports/` on the server. Whoever runs
# the study shouldn't need a shell to look at what they collected, so
# the files can be downloaded. Two files, two gates: the archive holds
# no names (researcher); the pseudonym map is the key from codes back to
# people (admin only, and the UI says what it is before handing it over).
# A file is served only if it is in the listing for that study — the
# name is matched against what is on disk, never joined into a path.


def _exports_dir() -> str:
    return os.path.join(os.path.dirname(get_registry().platform_path), "exports")


def _audit_download(
    action: str,
    actor: dict,
    filename: str,
    *,
    kind: str,
    directory: str | None = None,
    study_id: str | None = None,
    for_export: str | None = None,
) -> None:
    """Write the audit row for a file about to be sent (`audit_log.py`).
    Called before the response is built, and allowed to raise: a download
    that cannot be logged is not served."""
    path = os.path.join(directory or _exports_dir(), filename)
    detail = {"kind": kind, "size_bytes": os.path.getsize(path)}
    if for_export:
        detail["for_export"] = for_export
    reg = get_registry()
    with reg.platform_lock:
        audit_log.record(
            reg.platform_con(),
            action=action,
            actor_id=actor["id"],
            subject=filename,
            study_id=study_id,
            detail=detail,
        )


def _study_exports(study_id: str) -> list[dict]:
    """This study's archives, newest first."""
    import re

    pattern = re.compile(rf"^study-{re.escape(study_id)}-(\d{{8}}-\d{{6}})\.tar\.gz$")
    directory = _exports_dir()
    found = []
    if os.path.isdir(directory):
        for name in os.listdir(directory):
            m = pattern.match(name)
            path = os.path.join(directory, name)
            if not m or not os.path.isfile(path):
                continue
            stem = name[: -len(".tar.gz")]
            found.append(
                {
                    "name": name,
                    "created": m.group(1),
                    "size_bytes": os.path.getsize(path),
                    "pseudonym_file": (
                        f"{stem}.pseudonyms.json"
                        if os.path.isfile(os.path.join(directory, f"{stem}.pseudonyms.json"))
                        else None
                    ),
                }
            )
    return sorted(found, key=lambda e: e["created"], reverse=True)


@app.get("/api/admin/study/{study_id}/exports")
def admin_list_study_exports(study_id: str, actor: dict = Depends(auth.require_researcher)):
    """The archives already made for this study, newest first."""
    return {"exports": _study_exports(study_id.strip())}


def _study_releases(study_id: str) -> list[dict]:
    """This study's open-release archives (open_release.py), newest first."""
    import re

    pattern = re.compile(
        rf"^{open_release.PREFIX}-{re.escape(study_id)}-(\d{{8}}-\d{{6}})\.tar\.gz$"
    )
    directory = _exports_dir()
    found = []
    if os.path.isdir(directory):
        for name in os.listdir(directory):
            m = pattern.match(name)
            path = os.path.join(directory, name)
            if m and os.path.isfile(path):
                found.append(
                    {"name": name, "created": m.group(1), "size_bytes": os.path.getsize(path)}
                )
    return sorted(found, key=lambda e: e["created"], reverse=True)


@app.get("/api/admin/study/{study_id}/release")
def admin_release_preview(study_id: str, actor: dict = Depends(auth.require_admin)):
    """What an open release built now would hold — whose material is
    ready, whose review is still open and until when — and the releases
    already built. Admin only; counts and codes, no content."""
    con = get_registry().platform_con()
    if pdb.find_study_config(con, study_id) is None:
        raise HTTPException(404, "Study not found")
    return {**open_release.preview(con, study_id), "releases": _study_releases(study_id)}


@app.post("/api/admin/study/{study_id}/release")
def admin_build_release(study_id: str, actor: dict = Depends(auth.require_admin)):
    """Build the open release: for every participant the panel's ratings
    and their questionnaire answers under a code, and — for those who
    agreed and whose 14-day review is over — their own material, less
    what they withheld or removed. Admin only; in the audit log."""
    reg = get_registry()
    try:
        built = open_release.build(
            study_id.strip(),
            output_dir=_exports_dir(),
            built_by=actor["id"],
            reg=reg,
            load_base=_session_material,
        )
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    built.pop("archive", None)
    return {**built, "releases": _study_releases(study_id.strip())}


@app.get("/api/admin/study/{study_id}/releases/{name}")
def admin_download_release(study_id: str, name: str, actor: dict = Depends(auth.require_admin)):
    """Download one open-release archive. Admin only; in the audit log."""
    if name not in {e["name"] for e in _study_releases(study_id.strip())}:
        raise HTTPException(404, "No such release for this study")
    _audit_download(
        audit_log.EXPORT_DOWNLOADED, actor, name, kind="open_release", study_id=study_id.strip()
    )
    logger.info(
        "Open release downloaded: study=%s file=%s by actor=%d", study_id, name, actor["id"]
    )
    return FileResponse(
        os.path.join(_exports_dir(), name), media_type="application/gzip", filename=name
    )


@app.get("/api/admin/study/{study_id}/exports/{name}")
def admin_download_study_export(
    study_id: str, name: str, actor: dict = Depends(auth.require_researcher)
):
    """Download one archive. It contains no names — the pseudonym map
    is a separate file behind a separate, admin-only route."""
    if name not in {e["name"] for e in _study_exports(study_id.strip())}:
        raise HTTPException(404, "No such export for this study")
    _audit_download(
        audit_log.EXPORT_DOWNLOADED, actor, name, kind="study", study_id=study_id.strip()
    )
    logger.info(
        "Study export downloaded: study=%s file=%s by actor=%d", study_id, name, actor["id"]
    )
    return FileResponse(
        os.path.join(_exports_dir(), name), media_type="application/gzip", filename=name
    )


@app.get("/api/admin/study/{study_id}/exports/{name}/pseudonyms")
def admin_download_study_pseudonyms(
    study_id: str, name: str, actor: dict = Depends(auth.require_admin)
):
    """Download the pseudonym map that goes with an archive: the key
    from participant codes back to the names the researcher typed. Admin
    only. It must never travel with the archive or reach a repository."""
    match = next((e for e in _study_exports(study_id.strip()) if e["name"] == name), None)
    if match is None or not match["pseudonym_file"]:
        raise HTTPException(404, "No pseudonym map for this export")
    _audit_download(
        audit_log.KEY_DOWNLOADED,
        actor,
        match["pseudonym_file"],
        kind="study",
        study_id=study_id.strip(),
        for_export=name,
    )
    logger.warning(
        "Pseudonym map downloaded: study=%s file=%s by actor=%d",
        study_id,
        match["pseudonym_file"],
        actor["id"],
    )
    return FileResponse(
        os.path.join(_exports_dir(), match["pseudonym_file"]),
        media_type="application/json",
        filename=match["pseudonym_file"],
    )


# ─── Interview transcripts ───────────────────────────────────────
#
# Each participant is interviewed once, after the second session. The
# audio stays on the interviewer's device and is deleted within 72 hours;
# what comes here is the transcript's text and the confirmation that the
# audio is gone (interview_transcripts.py). The text is identifying:
# administrators only, one download at a time, every act in the audit
# log, nothing of it in any export.


class TranscriptUploadRequest(BaseModel):
    participant_id: int
    interview_date: str
    content: str
    # The uploader is confirming interview_transcripts.STATEMENT.
    audio_deleted: bool = False


class TranscriptRemoveRequest(BaseModel):
    reason: str


class TranscriptConfirmRequest(BaseModel):
    confirmed: bool = False


def _transcript_call(fn, **kwargs):
    """Run a transcript act under the platform lock and turn its refusals
    into the responses the page shows."""
    reg = get_registry()
    with reg.platform_lock:
        try:
            return fn(reg.platform_con(), **kwargs)
        except interview_transcripts.TranscriptError as e:
            raise HTTPException(422, detail={"user_message": str(e)}) from None
        except interview_transcripts.TranscriptConflict as e:
            raise HTTPException(409, detail={"status": e.code, "user_message": str(e)}) from None
        except LookupError as e:
            raise HTTPException(404, str(e)) from None


@app.get("/api/admin/study/{study_id}/transcripts")
def admin_list_transcripts(study_id: str, actor: dict = Depends(auth.require_admin)):
    """Which participants have an interview transcript on the server, who
    uploaded it, and whether the audio has been confirmed deleted. Never
    the text."""
    con = get_registry().platform_con()
    return {
        "study_id": study_id,
        "transcripts": interview_transcripts.list_for_study(con, study_id),
        "statement": {
            "version": interview_transcripts.STATEMENT_VERSION,
            "text": interview_transcripts.STATEMENT,
        },
        "audio_deletion_hours": interview_transcripts.AUDIO_DELETION_HOURS,
        "min_words": interview_transcripts.MIN_WORDS,
        "max_chars": interview_transcripts.MAX_CHARS,
        "reason_min_chars": interview_transcripts.REASON_MIN_CHARS,
    }


@app.post("/api/admin/study/{study_id}/transcripts")
def admin_upload_transcript(
    study_id: str, req: TranscriptUploadRequest, actor: dict = Depends(auth.require_admin)
):
    """Upload the text of a participant's interview. One per participant;
    `audio_deleted` records the uploader's confirmation that the audio
    and the local copies are gone — it can also be given afterwards."""
    participant = pdb.find_study_participant(get_registry().platform_con(), req.participant_id)
    if participant is None or participant["study_id"] != study_id:
        raise HTTPException(404, "No such participant in this study")
    _refuse_if_erased(get_registry().platform_con(), participant_id=participant["id"])
    return {
        "transcript": _transcript_call(
            interview_transcripts.upload,
            participant=participant,
            content=req.content,
            interview_date=req.interview_date,
            actor_id=actor["id"],
            audio_deleted=req.audio_deleted,
        )
    }


@app.post("/api/admin/study/{study_id}/transcripts/{transcript_id}/audio-deleted")
def admin_confirm_transcript_audio_deleted(
    study_id: str,
    transcript_id: int,
    req: TranscriptConfirmRequest,
    actor: dict = Depends(auth.require_admin),
):
    """Record that the person signed in has deleted the interview's audio
    and every local copy (`interview_transcripts.STATEMENT`)."""
    if not req.confirmed:
        raise HTTPException(
            422, detail={"user_message": "Tick the statement to confirm the deletion."}
        )
    return {
        "transcript": _transcript_call(
            interview_transcripts.confirm_audio_deleted,
            transcript_id=transcript_id,
            study_id=study_id,
            actor_id=actor["id"],
        )
    }


@app.get("/api/admin/study/{study_id}/transcripts/{transcript_id}")
def admin_download_transcript(
    study_id: str, transcript_id: int, actor: dict = Depends(auth.require_admin)
):
    """Download one transcript as a text file, named by study, code and
    date. Entered in the audit log before it is sent."""
    name, text = _transcript_call(
        interview_transcripts.read_for_download,
        transcript_id=transcript_id,
        study_id=study_id,
        actor_id=actor["id"],
    )
    return Response(
        content=text.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={**_attachment(name), "Cache-Control": "no-store"},
    )


@app.post("/api/admin/study/{study_id}/transcripts/{transcript_id}/remove")
def admin_remove_transcript(
    study_id: str,
    transcript_id: int,
    req: TranscriptRemoveRequest,
    actor: dict = Depends(auth.require_admin),
):
    """Take a transcript's text off the server, for a stated reason: the
    wrong file, or a participant's request. The row stays, saying what
    was held, who removed it, when and why."""
    return {
        "transcript": _transcript_call(
            interview_transcripts.remove,
            transcript_id=transcript_id,
            study_id=study_id,
            actor_id=actor["id"],
            reason=req.reason,
        )
    }


# ─── Phase D/8: post-session questionnaires ──────────────────────


class SurveySubmission(BaseModel):
    """Body for `POST /api/study/session/{id}/survey`. `responses`
    maps item id → integer value; validation against the instrument
    definition is strict (every item, no extras, in range)."""

    instrument: str
    responses: dict


@app.get("/api/study/instruments")
def study_instruments(session_id: int | None = None, actor: dict = Depends(auth.current_actor)):
    """The post-session instrument definitions, with version, in the
    order they are given: the four every session has and, for a session
    that is a participant's second (`session_id`), the five comparative
    questions after them. The frontend renders these dynamically; the
    export reproduces exactly what each participant saw."""
    from . import questionnaires

    comparative = False
    if session_id is not None:
        con = get_registry().platform_con()
        session = pdb.find_study_session(con, session_id)
        if session is None:
            raise HTTPException(404, f"Session #{session_id} not found")
        if actor["id"] != session["actor_id"] and actor.get("kind") not in (
            "admin",
            "researcher",
        ):
            raise HTTPException(403, "Not authorized to view this session's questionnaires")
        comparative = pdb.compares_two_sessions(con, session)
    return {"instruments": questionnaires.list_instruments(comparative=comparative)}


@app.post("/api/study/session/{session_id}/survey")
def submit_survey(
    session_id: int,
    req: SurveySubmission,
    actor: dict = Depends(auth.current_actor),
):
    """Store one questionnaire submission for a session. Owner /
    admin / researcher. Rejected whole on any validation error —
    partial submissions would poison the study data."""
    from . import questionnaires

    reg = get_registry()
    con = reg.platform_con()
    session = pdb.find_study_session(con, session_id)
    if session is None:
        raise HTTPException(404, f"Session #{session_id} not found")
    if actor["id"] != session["actor_id"] and actor.get("kind") not in (
        "admin",
        "researcher",
    ):
        raise HTTPException(403, "Not authorized to submit for this session")

    errors = questionnaires.validate_responses(req.instrument, req.responses)
    if errors:
        raise HTTPException(status_code=400, detail={"errors": errors})
    if req.instrument == questionnaires.COMPARATIVE and not pdb.compares_two_sessions(
        con, session
    ):
        raise HTTPException(
            status_code=400,
            detail={"errors": ["The comparative questions belong to a participant's session 2"]},
        )

    with reg.platform_lock:
        rid = pdb.record_survey_response(
            con,
            session_id=session_id,
            instrument=req.instrument,
            instrument_version=questionnaires.INSTRUMENT_VERSION,
            responses=req.responses,
        )
    logger.info("Survey stored: id=%d session=%d instrument=%s", rid, session_id, req.instrument)
    return {"id": rid, "session_id": session_id, "instrument": req.instrument}


@app.get("/api/study/session/{session_id}/surveys")
def list_session_surveys(
    session_id: int,
    actor: dict = Depends(auth.current_actor),
):
    """Submissions for one session, newest first. Owner / admin /
    researcher. The frontend uses this to mark instruments done."""
    con = get_registry().platform_con()
    session = pdb.find_study_session(con, session_id)
    if session is None:
        raise HTTPException(404, f"Session #{session_id} not found")
    if actor["id"] != session["actor_id"] and actor.get("kind") not in (
        "admin",
        "researcher",
    ):
        raise HTTPException(403, "Not authorized to view this session's surveys")
    return {"surveys": pdb.list_survey_responses_for_session(con, session_id)}


@app.get("/api/admin/study/surveys")
def admin_list_surveys(
    instrument: str | None = None,
    actor: dict = Depends(auth.require_researcher),
):
    """Researcher cohort view of all questionnaire submissions."""
    return {
        "surveys": pdb.list_survey_responses(get_registry().platform_con(), instrument=instrument)
    }


# ─── Text judging: blinded absolute ratings of submitted texts ──────


@app.get("/api/admin/study/judges")
def admin_list_judges(actor: dict = Depends(auth.require_researcher)):
    """Judge accounts a researcher can assign work to. (The full user
    list is admin-only; researchers need just this slice.)"""
    return {"judges": pdb.list_judges(get_registry().platform_con())}


def _pairs_ready(con, study_id: str) -> list[dict]:
    """Participants whose two texts can be given to a judge: both are in,
    and they have not been erased (an erased text keeps its row — the
    ratings of it stay — but there is nothing left to read)."""
    return [
        e
        for e in pdb.list_participants_with_both_texts(con, study_id)
        if not withdrawal.is_erased(con, e["participant"]["id"])
    ]


def _text_label(con, text: dict) -> dict:
    """The researcher's (unblinded) view of a submitted text."""
    session = pdb.find_study_session(con, text["session_id"]) or {}
    token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
    participant = (
        pdb.find_study_participant(con, token["participant_id"])
        if token.get("participant_id") is not None
        else None
    )
    return {
        "text_id": text["id"],
        "session_id": text["session_id"],
        "participant_code": participant["participant_code"] if participant else None,
        "period": token.get("period"),
        "condition": text["condition"],
        "topic_title": text["topic_title"],
        "word_count": text["word_count"],
        "submitted_at": text["submitted_at"],
        # The writer withdrew and the text's content was deleted; the
        # panel's ratings of it are kept.
        "erased": bool(participant and withdrawal.is_erased(con, participant["id"])),
    }


@app.get("/api/admin/study/{study_id}/texts")
def admin_list_study_texts(study_id: str, actor: dict = Depends(auth.require_researcher)):
    """Submitted texts in a study, with how far the panel has got —
    per text (how many judges have rated it) and per judge (pairs
    completed, guesses given). Metadata only — the researcher assigns
    and tracks; reading the texts is the panel's job (and the export's)."""
    con = get_registry().platform_con()
    assignments = pdb.list_text_assignments_for_study(con, study_id)
    pairs = pdb.list_text_pairs_for_study(con, study_id)
    out = []
    for text in pdb.list_study_texts(con, study_id=study_id):
        mine = [a for a in assignments if a["text_id"] == text["id"]]
        out.append(
            {
                **_text_label(con, text),
                "assigned": len(mine),
                "rated": sum(1 for a in mine if a["status"] == "completed"),
            }
        )
    judges = {j["id"]: j for j in pdb.list_judges(con)}
    checklist = coverage_checklist.current(con, study_id)
    progress = {}
    for pair in pairs:
        if pair["status"] != "completed" and withdrawal.is_erased(con, pair["participant_id"]):
            continue  # cannot be finished: the texts were erased
        row = progress.setdefault(
            pair["judge_actor_id"],
            {
                "judge_actor_id": pair["judge_actor_id"],
                "display_name": judges.get(pair["judge_actor_id"], {}).get("display_name", "—"),
                "assigned": 0,
                "completed": 0,
                "texts_rated": 0,
                "guesses": 0,
                "guesses_required": 0,
                # Rated texts that have answers to the study's current
                # coverage checklist (None: the study has no checklist).
                "checklists": 0 if checklist else None,
                "consent": judge_consent.panel_view(con, study_id, pair["judge_actor_id"]),
                "withdrawn": withdrawal.judge_state(con, study_id, pair["judge_actor_id"]),
            },
        )
        row["assigned"] += 1
        row["completed"] += pair["status"] == "completed"
        row["guesses_required"] += 2
        for text_id in (pair["label_a_text_id"], pair["label_b_text_id"]):
            a = pdb.find_text_assignment_for_pair_text(con, pair["id"], text_id)
            row["texts_rated"] += bool(a and a["status"] == "completed")
            if checklist and a and a["status"] == "completed":
                row["checklists"] += (
                    coverage_checklist.answered(con, a["id"], checklist) is not None
                )
            row["guesses"] += (
                pdb.latest_condition_guess(con, pair["judge_actor_id"], text_id) is not None
            )
    ready = _pairs_ready(con, study_id)
    return {
        "study_id": study_id,
        "texts": out,
        "pairs_available": len(ready),
        "judges": list(progress.values()),
        "checklist": coverage_checklist.summary(con, study_id)["checklist"],
        "checklist_pass": coverage_checklist.summary(con, study_id)["pass"],
    }


class ChecklistUploadRequest(BaseModel):
    """Body for uploading the coverage checklist: the file's text."""

    content: str


@app.get("/api/admin/study/{study_id}/checklist")
def admin_get_checklist(study_id: str, actor: dict = Depends(auth.require_researcher)):
    """The study's coverage checklist: its version and how many points
    each topic has. A study without one asks no checklist of its judges."""
    con = get_registry().platform_con()
    if pdb.find_study_config(con, study_id) is None:
        raise HTTPException(404, "Study not found")
    return coverage_checklist.summary(con, study_id)


@app.post("/api/admin/study/{study_id}/checklist")
def admin_upload_checklist(
    study_id: str, req: ChecklistUploadRequest, actor: dict = Depends(auth.require_researcher)
):
    """Upload the study's coverage checklist (the file's text). In the
    audit log. Judges are not shown it until the checklist pass is opened
    (`admin_open_checklist_pass`) and their own ratings are complete."""
    reg = get_registry()
    with reg.platform_lock:
        try:
            coverage_checklist.upload(
                reg.platform_con(), study_id=study_id, content=req.content, actor_id=actor["id"]
            )
        except coverage_checklist.ChecklistError as e:
            raise HTTPException(422, detail={"user_message": str(e)}) from None
        except coverage_checklist.ChecklistConflict as e:
            raise HTTPException(409, detail={"status": e.code, "user_message": str(e)}) from None
        except LookupError as e:
            raise HTTPException(404, str(e)) from None
    return coverage_checklist.summary(reg.platform_con(), study_id)


@app.post("/api/admin/study/{study_id}/checklist/open-pass")
def admin_open_checklist_pass(study_id: str, actor: dict = Depends(auth.require_researcher)):
    """Say that no more pairs will be assigned in this study, and so open
    the checklist pass: each judge whose queue is complete is then shown
    the checklist, and their ratings and rankings stand as they are. It
    is done once and cannot be undone."""
    reg = get_registry()
    with reg.platform_lock:
        try:
            coverage_checklist.open_pass(
                reg.platform_con(), study_id=study_id, actor_id=actor["id"]
            )
        except coverage_checklist.ChecklistConflict as e:
            raise HTTPException(409, detail={"status": e.code, "user_message": str(e)}) from None
        except LookupError as e:
            raise HTTPException(404, str(e)) from None
    return coverage_checklist.summary(reg.platform_con(), study_id)


@app.post("/api/admin/study/{study_id}/text-assignments")
def admin_assign_texts(
    study_id: str,
    req: TextAssignmentRequest,
    actor: dict = Depends(auth.require_researcher),
):
    """Assign participants' pairs of texts to a judge — by default every
    participant with both texts submitted whom the judge doesn't already
    have, so the button can be pressed again as more pairs complete. Each
    pair draws a random queue position (every judge meets the pairs in
    their own order) and its own A/B labelling (which text is "A" is
    decided per participant *and* per judge)."""
    import random

    reg = get_registry()
    con = reg.platform_con()
    judge = pdb.find_actor_by_id(con, req.judge_actor_id)
    if judge is None or judge.get("kind") != "judge":
        raise HTTPException(404, "Judge not found")
    if withdrawal.judge_withdrawn(con, study_id, req.judge_actor_id):
        raise HTTPException(
            409,
            {
                "status": "withdrawn",
                "user_message": "This judge has withdrawn from the study: nothing more is "
                "assigned to them.",
            },
        )
    if coverage_checklist.pass_opening(con, study_id) is not None:
        raise HTTPException(
            409,
            {
                "status": "checklist_pass_open",
                "user_message": "The checklist pass is open in this study, so nothing more is "
                "assigned: a judge who has seen the checklist cannot rate a new text as if "
                "they had not.",
            },
        )
    ready = {e["participant"]["id"]: e for e in _pairs_ready(con, study_id)}
    wanted = list(ready) if req.participant_ids is None else req.participant_ids
    unknown = [pid for pid in wanted if pid not in ready]
    if unknown:
        raise HTTPException(
            404, f"Not participants of '{study_id}' with both texts submitted: {unknown}"
        )

    rng = random.SystemRandom()
    created = []
    with reg.platform_lock:
        for pid in wanted:
            first, second = ready[pid]["texts"][1], ready[pid]["texts"][2]
            a, b = (first, second) if rng.random() < 0.5 else (second, first)
            new_id = pdb.create_text_pair_assignment(
                con,
                study_id=study_id,
                participant_id=pid,
                judge_actor_id=req.judge_actor_id,
                label_a_text_id=a["id"],
                label_b_text_id=b["id"],
                assigned_by=actor["id"],
                position=rng.random(),
            )
            if new_id is not None:
                created.append(new_id)
    logger.info(
        "Text pair assignments: study=%s judge=%d created=%d already_had=%d (by %d)",
        study_id,
        req.judge_actor_id,
        len(created),
        len(wanted) - len(created),
        actor["id"],
    )
    return {
        "created": len(created),
        "already_assigned": len(wanted) - len(created),
        "pair_ids": created,
    }


@app.get("/api/judge/rubric")
def judge_rubric(actor: dict = Depends(auth.require_judge)):
    return text_judging.rubric()


def _judge_pair(con, pair_id: int, actor: dict) -> dict:
    pair = pdb.find_text_pair(con, pair_id)
    if pair is None:
        raise HTTPException(404, "Pair not found")
    if pair["judge_actor_id"] != actor["id"] and actor.get("kind") != "admin":
        raise HTTPException(403, "Not your pair")
    if withdrawal.is_erased(con, pair["participant_id"]):
        raise HTTPException(
            409,
            detail={
                "status": "erased",
                "user_message": "This pair is no longer available: its writer withdrew from "
                "the study and their texts were deleted. What you had rated is kept.",
            },
        )
    if pair["judge_actor_id"] == actor["id"] and withdrawal.judge_withdrawn(
        con, pair["study_id"], actor["id"]
    ):
        raise HTTPException(
            409,
            detail={
                "status": "withdrawn",
                "user_message": "You have withdrawn from this study, so its texts are no "
                "longer open to you. Please write to the study team if that is not right.",
            },
        )
    # No consent, no rating (judge_consent.py): a judge's pairs in a study
    # with a judges' consent form stay shut until theirs is in.
    if pair["judge_actor_id"] == actor["id"] and judge_consent.missing(
        con, pair["study_id"], actor["id"]
    ):
        raise HTTPException(
            409,
            detail={
                "status": "consent_required",
                "user_message": "Before you rate these texts, the study needs your consent "
                "form. It is at the top of your queue.",
            },
        )
    return pair


def _judge_pairs(con, actor_id: int) -> list[dict]:
    """A judge's queue: their pairs, in their own order — less those of a
    study whose judges' consent form they have not completed yet."""
    held: dict[str, bool] = {}
    out = []
    for pair in pdb.list_text_pairs_for_judge(con, actor_id):
        if withdrawal.is_erased(con, pair["participant_id"]):
            continue  # the texts are gone; what was rated is kept, and not reopened
        study_id = pair["study_id"]
        if study_id not in held:
            held[study_id] = withdrawal.judge_withdrawn(
                con, study_id, actor_id
            ) or judge_consent.missing(con, study_id, actor_id)
        if not held[study_id]:
            out.append(pair)
    return out


def _pair_text_id(pair: dict, label: str) -> int:
    if label not in text_judging.LABELS:
        raise HTTPException(400, {"user_message": "label must be 'A' or 'B'"})
    return pair["label_a_text_id"] if label == "A" else pair["label_b_text_id"]


def _judge_pair_status(con, pair: dict) -> dict:
    """What the judge has done on a pair: which labels are rated, and
    whether it is ranked."""
    rated = {}
    for label in text_judging.LABELS:
        a = pdb.find_text_assignment_for_pair_text(con, pair["id"], _pair_text_id(pair, label))
        rated[label] = bool(a and a["status"] == "completed")
    ranking = pdb.latest_pair_ranking(con, pair["id"])
    preferred = None
    if ranking is not None:
        preferred = "A" if ranking["preferred_text_id"] == pair["label_a_text_id"] else "B"
    return {"rated": rated, "ranked": ranking is not None, "preferred": preferred}


def _checklist_pass(con, actor_id: int) -> dict:
    """Where a judge stands with the coverage checklist. It is a pass of
    its own, after the ratings: in each study that has a checklist it is
    theirs to do once the study team has opened the pass (no more pairs
    will be assigned) **and** every pair of theirs in that study is rated
    and ranked. `texts` are the (pair, text id, assignment, checklist row)
    they then answer for; `waiting_for_staff` says their ratings are in
    and the pass has not been opened yet."""
    by_study: dict[str, list[dict]] = {}
    for pair in _judge_pairs(con, actor_id):
        by_study.setdefault(pair["study_id"], []).append(pair)
    texts, done, waiting, studies = [], 0, False, set()
    for study_id, pairs in by_study.items():
        checklist = coverage_checklist.current(con, study_id)
        if checklist is None or any(p["status"] != "completed" for p in pairs):
            continue
        if coverage_checklist.pass_opening(con, study_id) is None:
            waiting = True
            continue
        studies.add(study_id)
        for pair in pairs:
            for label in text_judging.LABELS:
                text_id = _pair_text_id(pair, label)
                assignment = pdb.find_text_assignment_for_pair_text(con, pair["id"], text_id)
                if assignment is None:
                    continue
                answered = coverage_checklist.answered(con, assignment["id"], checklist)
                done += answered is not None
                texts.append(
                    {"pair": pair, "label": label, "text_id": text_id, "assignment": assignment}
                )
    return {
        "open": bool(studies),
        "required": len(texts),
        "done": done,
        "waiting_for_staff": waiting,
        "texts": texts,
        "studies": studies,
    }


def _ratings_locked(con, pair: dict, actor_id: int) -> bool:
    """A judge's ratings and rankings in a study stand as they are from
    the moment the checklist pass is theirs to do: what they see in it
    must not find its way back into the ratings."""
    return pair["judge_actor_id"] == actor_id and (
        pair["study_id"] in _checklist_pass(con, actor_id)["studies"]
    )


def _refuse_if_locked(con, pair: dict, actor: dict) -> None:
    if _ratings_locked(con, pair, actor["id"]):
        raise HTTPException(
            409,
            detail={
                "status": "locked",
                "user_message": "Your ratings and rankings are complete and the checklist step "
                "has begun, so they can no longer be changed. If one of them is a mistake, "
                "write to the study team.",
            },
        )


def _guessing(con, actor_id: int) -> dict:
    """The guessing pass, which comes last: open once every pair in the
    judge's queue is completed and — where a study has a coverage
    checklist — the checklist pass is done too; how many of the texts
    have a guess."""
    pairs = _judge_pairs(con, actor_id)
    completed = [p for p in pairs if p["status"] == "completed"]
    guessed = sum(
        pdb.latest_condition_guess(con, actor_id, tid) is not None
        for p in pairs
        for tid in (p["label_a_text_id"], p["label_b_text_id"])
    )
    checklist = _checklist_pass(con, actor_id)
    return {
        "open": bool(pairs)
        and len(completed) == len(pairs)
        and not checklist["waiting_for_staff"]
        and checklist["done"] == checklist["required"],
        "required": 2 * len(pairs),
        "done": guessed,
    }


@app.get("/api/judge/pairs")
def judge_pair_queue(actor: dict = Depends(auth.require_judge)):
    """The judge's pairs, in that judge's own random order. Just enough
    to show a queue: the two topics, and what is still to do. Nothing
    here says who wrote a text or how."""
    con = get_registry().platform_con()
    queue = []
    for pair in _judge_pairs(con, actor["id"]):
        topics = {}
        for label in text_judging.LABELS:
            text = pdb.find_study_text(con, _pair_text_id(pair, label)) or {}
            topics[label] = text.get("topic_title", "")
        queue.append(
            {
                "pair_id": pair["id"],
                "status": pair["status"],
                "topics": topics,
                **_judge_pair_status(con, pair),
            }
        )
    checklist = _checklist_pass(con, actor["id"])
    return {
        "pairs": queue,
        # The coverage checklist, a pass of its own after the ratings.
        "checklist": {k: checklist[k] for k in ("open", "required", "done", "waiting_for_staff")},
        "guessing": _guessing(con, actor["id"]),
        # How many consent forms stand between the judge and pairs not
        # shown here (GET /api/judge/consent has them).
        "consent_outstanding": len(_judge_consent_overview(con, actor["id"])["outstanding"]),
    }


@app.get("/api/judge/pairs/{pair_id}")
def judge_view_pair(pair_id: int, actor: dict = Depends(auth.require_judge)):
    """One pair to rate, **blinded**: for each label, the topic the
    writer was given, its brief, the text, and the judge's own latest
    rating; the rubric; the judge's ranking. Never the condition, the
    participant, the session, the period, or a text id — the pair id is
    the only identifier, and it is the judge's own."""
    con = get_registry().platform_con()
    pair = _judge_pair(con, pair_id, actor)
    texts = {}
    for label in text_judging.LABELS:
        text_id = _pair_text_id(pair, label)
        text = pdb.find_study_text(con, text_id)
        if text is None:
            raise HTTPException(404, "A text of this pair is gone")
        session = pdb.find_study_session(con, text["session_id"]) or {}
        token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
        assignment = pdb.find_text_assignment_for_pair_text(con, pair_id, text_id)
        latest = pdb.latest_text_rating(con, assignment["id"]) if assignment else None
        texts[label] = {
            "topic_title": text["topic_title"],
            "topic_brief": token.get("topic_brief", ""),
            "content": text["content"],
            "word_count": text["word_count"],
            "rating": ({k: latest[k] for k in ("ratings", "justifications")} if latest else None),
        }
    return {
        "pair_id": pair_id,
        "status": pair["status"],
        "texts": texts,
        "rubric": text_judging.rubric(),
        # Once the checklist pass has begun for this judge, their ratings
        # and rankings stand as they are.
        "locked": _ratings_locked(con, pair, actor["id"]),
        **_judge_pair_status(con, pair),
    }


@app.post("/api/judge/pairs/{pair_id}/rate")
def judge_rate_pair_text(
    pair_id: int, req: PairRatingRequest, actor: dict = Depends(auth.require_judge)
):
    """Submit (or revise) the rating of one of the pair's texts: every
    dimension scored, a one-sentence justification per dimension.
    Validated strictly and rejected whole on any error. A revision is a
    new row; the newest counts and the earlier ones are kept."""
    try:
        ratings = text_judging.validate_ratings(req.ratings)
        justifications = text_judging.validate_justifications(req.justifications)
    except ValueError as e:
        raise HTTPException(400, {"user_message": str(e)}) from None
    if req.seconds_spent is not None and req.seconds_spent < 0:
        raise HTTPException(400, "seconds_spent can't be negative")

    reg = get_registry()
    con = reg.platform_con()
    pair = _judge_pair(con, pair_id, actor)
    text_id = _pair_text_id(pair, req.label)
    assignment = pdb.find_text_assignment_for_pair_text(con, pair_id, text_id)
    if assignment is None:
        raise HTTPException(404, "The text for this pair is gone")
    _refuse_if_locked(con, pair, actor)
    with reg.platform_lock:
        rating_id = pdb.record_text_rating(
            con,
            assignment_id=assignment["id"],
            rubric_version=text_judging.RUBRIC_VERSION,
            ratings=ratings,
            justifications=justifications,
            seconds_spent=req.seconds_spent,
        )
        pdb.complete_pair_if_done(con, pair_id)
    logger.info(
        "Text rated: pair=%d label=%s judge=%d rating_id=%d rubric=v%s seconds_spent=%s",
        pair_id,
        req.label,
        actor["id"],
        rating_id,
        text_judging.RUBRIC_VERSION,
        req.seconds_spent,
    )
    return {"id": rating_id, "pair_id": pair_id, "label": req.label, "status": "submitted"}


@app.post("/api/judge/pairs/{pair_id}/rank")
def judge_rank_pair(
    pair_id: int, req: PairRankingRequest, actor: dict = Depends(auth.require_judge)
):
    """Which of the pair is the better introduction to its topic. Both
    texts must be rated first. Every ranking is kept; the newest counts."""
    reg = get_registry()
    con = reg.platform_con()
    pair = _judge_pair(con, pair_id, actor)
    _refuse_if_locked(con, pair, actor)
    preferred_id = _pair_text_id(pair, req.preferred)
    status = _judge_pair_status(con, pair)
    if not all(status["rated"].values()):
        raise HTTPException(400, {"user_message": "Rate both texts before ranking the pair"})
    if req.seconds_spent is not None and req.seconds_spent < 0:
        raise HTTPException(400, "seconds_spent can't be negative")
    with reg.platform_lock:
        ranking_id = pdb.record_pair_ranking(
            con,
            pair_id=pair_id,
            preferred_text_id=preferred_id,
            rubric_version=text_judging.RUBRIC_VERSION,
            seconds_spent=req.seconds_spent,
        )
        completed = pdb.complete_pair_if_done(con, pair_id)
    logger.info(
        "Pair ranked: pair=%d preferred=%s judge=%d ranking_id=%d completed=%s",
        pair_id,
        req.preferred,
        actor["id"],
        ranking_id,
        completed,
    )
    return {
        "id": ranking_id,
        "pair_id": pair_id,
        "preferred": req.preferred,
        "completed": completed,
    }


class ChecklistAnswersRequest(BaseModel):
    """Body for `POST /api/judge/checklists`: one text of one pair, and
    an answer — the index of the option chosen — for every point."""

    pair_id: int
    label: str
    answers: dict


@app.get("/api/judge/checklists")
def judge_checklists(actor: dict = Depends(auth.require_judge)):
    """The checklist pass — open only once the judge's ratings and
    rankings are complete and the study team has closed the queue: each
    text, as the judge knows it (pair and label, its topic and the text
    itself), with the points of its topic and the judge's answers so far."""
    con = get_registry().platform_con()
    state = _checklist_pass(con, actor["id"])
    items = []
    for entry in state["texts"]:
        text = pdb.find_study_text(con, entry["text_id"]) or {}
        view = coverage_checklist.judge_view(
            con,
            entry["assignment"]["id"],
            coverage_checklist.for_text(con, entry["pair"]["study_id"], text),
        )
        if view is None:
            continue
        items.append(
            {
                "pair_id": entry["pair"]["id"],
                "label": entry["label"],
                "topic_title": text.get("topic_title", ""),
                "content": text.get("content", ""),
                "word_count": text.get("word_count"),
                "checklist": view,
            }
        )
    return {
        **{k: state[k] for k in ("open", "required", "done", "waiting_for_staff")},
        "items": items,
    }


@app.post("/api/judge/checklists")
def judge_checklist_answer(
    req: ChecklistAnswersRequest, actor: dict = Depends(auth.require_judge)
):
    """A judge's answers to the coverage checklist for one text. Every
    submission is kept; the newest counts."""
    reg = get_registry()
    con = reg.platform_con()
    pair = _judge_pair(con, req.pair_id, actor)
    if pair["study_id"] not in _checklist_pass(con, actor["id"])["studies"]:
        raise HTTPException(
            400,
            {"user_message": "The checklist step opens once every pair in your queue is rated "
             "and ranked and the study team has closed the queue."},
        )  # fmt: skip
    text_id = _pair_text_id(pair, req.label)
    assignment = pdb.find_text_assignment_for_pair_text(con, req.pair_id, text_id)
    text = pdb.find_study_text(con, text_id)
    checklist = coverage_checklist.for_text(con, pair["study_id"], text) if text else None
    if assignment is None or checklist is None:
        raise HTTPException(404, "There is no checklist for this text")
    try:
        answers = coverage_checklist.validate_answers(checklist, req.answers)
    except coverage_checklist.ChecklistError as e:
        raise HTTPException(400, {"user_message": str(e)}) from None
    with reg.platform_lock:
        response_id = coverage_checklist.record(
            con, assignment_id=assignment["id"], checklist=checklist, answers=answers
        )
    logger.info(
        "Checklist answered: pair=%d label=%s judge=%d response_id=%d checklist=v%s",
        req.pair_id,
        req.label,
        actor["id"],
        response_id,
        checklist["version"],
    )
    return {"id": response_id, "pair_id": req.pair_id, "label": req.label, "status": "submitted"}


@app.get("/api/judge/guesses")
def judge_guesses(actor: dict = Depends(auth.require_judge)):
    """The guessing pass — open only once every pair in the judge's
    queue is rated and ranked: each text, as the judge knows it (pair
    and label, with its topic and the text itself, so the guess is made
    with the text in view), and the judge's latest guess."""
    con = get_registry().platform_con()
    guessing = _guessing(con, actor["id"])
    items = []
    if guessing["open"]:
        for pair in _judge_pairs(con, actor["id"]):
            for label in text_judging.LABELS:
                text_id = _pair_text_id(pair, label)
                text = pdb.find_study_text(con, text_id) or {}
                latest = pdb.latest_condition_guess(con, actor["id"], text_id)
                items.append(
                    {
                        "pair_id": pair["id"],
                        "label": label,
                        "topic_title": text.get("topic_title", ""),
                        "content": text.get("content", ""),
                        "word_count": text.get("word_count"),
                        "guess": latest["guess"] if latest else None,
                        "confidence": latest["confidence"] if latest else None,
                    }
                )
    return {**guessing, "items": items, "options": text_judging.rubric()["condition_guess"]}


@app.post("/api/judge/guesses")
def judge_guess(req: ConditionGuessRequest, actor: dict = Depends(auth.require_judge)):
    """A guess at one text's condition, with a confidence — after all
    assessments, so the guess can't colour the ratings. Every guess is
    kept; the newest per text counts."""
    if req.guess not in text_judging.CONDITION_GUESSES:
        raise HTTPException(
            400, {"user_message": "guess must be 'elenchus', 'baseline' or 'unsure'"}
        )
    if req.confidence is not None and not (
        text_judging.CONFIDENCE_MIN <= req.confidence <= text_judging.CONFIDENCE_MAX
    ):
        raise HTTPException(
            400,
            {
                "user_message": f"confidence must be between {text_judging.CONFIDENCE_MIN} "
                f"and {text_judging.CONFIDENCE_MAX}"
            },
        )
    reg = get_registry()
    con = reg.platform_con()
    pair = _judge_pair(con, req.pair_id, actor)
    if not _guessing(con, actor["id"])["open"]:
        raise HTTPException(
            400, {"user_message": "Rate and rank every pair in your queue before guessing"}
        )
    text_id = _pair_text_id(pair, req.label)
    with reg.platform_lock:
        guess_id = pdb.record_condition_guess(
            con,
            judge_actor_id=actor["id"],
            text_id=text_id,
            guess=req.guess,
            confidence=req.confidence,
            rubric_version=text_judging.RUBRIC_VERSION,
        )
    logger.info(
        "Condition guess: pair=%d label=%s judge=%d guess=%s confidence=%s",
        req.pair_id,
        req.label,
        actor["id"],
        req.guess,
        req.confidence,
    )
    return {"id": guess_id, "pair_id": req.pair_id, "label": req.label, "status": "submitted"}


# ─── Phase D/2: participant session state machine ──────────────────


class AdvanceSessionRequest(BaseModel):
    """Body for `POST /api/study/session/advance`."""

    to_state: str


@app.get("/api/study/session")
async def study_session_current(actor: dict = Depends(auth.current_actor)):
    """Return the participant's currently-live session, or 404 if
    they don't have one. The frontend hits this on every page load
    to decide whether to show the briefing / tutorial / dialectic
    interface / post-session summary / questionnaire. An `active`
    session past its task length is ended here, by the clock."""
    session = pdb.find_live_session_for_actor(get_registry().platform_con(), actor["id"])
    if session is None:
        raise HTTPException(404, "No active study session for this participant")
    if _time_is_up(session):
        return _study_session_payload(await _end_task_by_timeout(session))
    return _study_session_payload(session)


@app.get("/api/study/session/clock")
def study_session_clock(actor: dict = Depends(auth.current_actor)):
    """Where the participant's clock stands — what the page asks every
    few seconds during the main task, so that a pause (and its end, and
    time given back) reaches it without a reload. Reads only: an overdue
    task is ended by `GET /api/study/session`, which the page calls when
    its own clock runs out or when the state here is not the one it has."""
    session = pdb.find_live_session_for_actor(get_registry().platform_con(), actor["id"])
    if session is None:
        raise HTTPException(404, "No active study session for this participant")
    return {"id": session["id"], "state": session["state"], **_task_clock(session)}


# How long the main task is meant to take. Guidance, not a cutoff: the
# participant sees an elapsed timer and a soft warning as the time runs
# down and again when it is up, and ends the task themselves. Override
# A study can set its own length (`study_configs.task_minutes`, Study
# tab) — a TRAINING study at 5 minutes beside a PILOT at 60; this is the
# server-wide default for studies that don't (ELENCHUS_TASK_MINUTES).
def _task_minutes(study_id: str | None = None) -> int:
    if study_id:
        config = pdb.find_study_config(get_registry().platform_con(), study_id)
        if config and config.get("task_minutes"):
            return int(config["task_minutes"])
    try:
        return max(1, int(os.environ.get("ELENCHUS_TASK_MINUTES", "60")))
    except ValueError:
        return 60


PRACTICE_TOPIC_TITLE = "Practice: kinds of pets"
PRACTICE_TOPIC_BRIEF = (
    "A warm-up to try the interface. Write two or three sentences introducing the "
    "kinds of pets people keep and how you would group them. This text is not part "
    "of the study."
)


def _study_session_payload(session: dict) -> dict:
    """The participant-facing view of a study session: the lifecycle
    row plus what the working screen needs — the writing task, the
    timer, and whether the text is already in. Every route that hands
    the frontend a session goes through here, because the frontend
    replaces its session object with whatever a route returns."""
    con = get_registry().platform_con()
    token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
    task_minutes = _task_minutes(token.get("study_id"))
    text = pdb.find_study_text_for_session(con, session["id"])
    payload = {
        **session,
        "topic_title": token.get("topic_title", ""),
        "topic_brief": token.get("topic_brief", ""),
        "practice_topic_title": PRACTICE_TOPIC_TITLE,
        "practice_topic_brief": PRACTICE_TOPIC_BRIEF,
        # The first draft is the positum; the dialogue is locked until it
        # exists (design-notes/text-as-positum.md). Read from the working
        # base's snapshots, so a reload or another device sees the truth.
        **_positum_status(session),
        "task_minutes": task_minutes,
        "soft_warning_minutes": sorted({max(1, task_minutes - 10), task_minutes}),
        # Time on the task: less the pauses, less any time given back.
        **_task_clock(session),
        "text_submitted": text is not None,
        # The way back to the participant's own page, where the next
        # session (and what follows) is — None for a hand-issued link.
        "participant_page_token": (
            participant_page.token_for(con, token["participant_id"])
            if token.get("participant_id") is not None
            else None
        ),
        # Their review of their own material has opened (it does when
        # their last session ends): the last screen says where it is.
        "material_review": (
            token.get("participant_id") is not None
            and material_review.find(con, token["participant_id"]) is not None
        ),
        # The task was ended by the clock (the hard stop), so every screen
        # after it can say so — read from the record, not remembered.
        "timed_out": bool(text and text.get("submitted_by") == "timeout"),
        # Their second session, after a first with a text: five questions
        # comparing the two follow the questionnaires, and the last screen
        # keeps the answers in view for the interview that starts from them.
        "compares_two_sessions": pdb.compares_two_sessions(con, session),
        "comparison": _comparison_given(con, session),
    }
    # The token is the participant's credential; the page doesn't need it back.
    payload.pop("study_token", None)
    return payload


def _comparison_given(con, session: dict) -> list[dict] | None:
    """The participant's own answers to the comparative questions, once
    the session is complete. None before that, and where there are none."""
    from . import questionnaires

    if session.get("state") != "complete":
        return None
    for row in pdb.list_survey_responses_for_session(con, session["id"]):  # newest first
        if row["instrument"] == questionnaires.COMPARATIVE:
            return questionnaires.comparison_answers(row["responses"])
    return None


def _positum_status(session: dict) -> dict:
    """`positum_done` (the working base's dialogue has begun from a
    draft) and `positum_min` (what a draft needs before it can). Both
    None outside the two working states."""
    if session.get("state") not in ("tutorial", "active"):
        return {"positum_done": None, "positum_min": None}
    tutorial = session["state"] == "tutorial"
    try:
        base = _study_working_base(session)
        handle = get_registry().get_handle(base)
        done = study_text.positum_snapshot(handle.state.base.con) is not None
    except Exception:
        logger.debug("Could not read positum status for session %s", session.get("id"))
        done = False
    return {"positum_done": done, "positum_min": study_text.positum_minimum(tutorial=tutorial)}


# ── The hard stop (Registered Report §2.4) ───────────────────────────
#
# The main task ends at the study's task length whether or not the
# participant has pressed FINISH: the text is submitted as it stands —
# even empty — and the session moves on. The clock is the database's
# (`state_changed_at` → now), so a closed laptop or a reloaded page
# changes nothing. Enforcement is server-side: `GET /api/study/session`
# finalizes an overdue session, and every route that would change a
# task base or its text refuses once the limit has passed (409 with
# `task_ended`), which sends the page back to that GET. The reminders
# before the limit are unchanged.


def _task_limit_seconds(session: dict) -> int:
    con = get_registry().platform_con()
    token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
    return _task_minutes(token.get("study_id")) * 60


def _task_clock(session: dict) -> dict:
    """Where a session's clock stands. `state_elapsed_seconds` is the
    time in the current state by the database's clock — and, on the main
    task, less the pauses and less any time given back (session_clock.py):
    time on the task. `paused` is true while the administrator has the
    clock stopped. Outside the main task there is nothing to subtract."""
    con = get_registry().platform_con()
    raw = pdb.session_state_elapsed_seconds(con, session["id"])
    if session.get("state") != "active":
        return {
            "state_elapsed_seconds": raw,
            "paused": False,
            "paused_seconds": 0,
            "time_given_back_seconds": 0,
        }
    totals = session_clock.totals(con, session["id"])
    return {
        "state_elapsed_seconds": session_clock.effective_elapsed(raw, totals),
        "paused": totals["paused"],
        "paused_seconds": totals["paused_seconds"],
        "time_given_back_seconds": totals["time_given_back_seconds"],
    }


def _time_is_up(session: dict) -> bool:
    """Whether an `active` session has reached its task length — by time
    on the task, and never while the clock is paused (which is what lets
    an administrator stop the clock on a session a failure has carried
    past its limit, give the time back, and resume)."""
    if session.get("state") != "active" or not session.get("base_id"):
        return False
    clock = _task_clock(session)
    if clock["paused"]:
        return False
    elapsed = clock["state_elapsed_seconds"]
    return elapsed is not None and elapsed >= _task_limit_seconds(session)


def _is_paused(session: dict) -> bool:
    if session.get("state") != "active":
        return False
    con = get_registry().platform_con()
    return session_clock.running_pause(con, session["id"]) is not None


_TASK_ENDED = {
    "task_ended": True,
    "user_message": "Time is up — your text has been submitted as it stood.",
}
_RECORD_CLOSED = {
    "task_ended": True,
    "user_message": "This session's task has ended; its record is closed.",
}
# While the administrator has the clock stopped the task takes no turn
# and cannot be finished: a pause is a break, not time off the clock to
# work in. (A draft still on its way is saved — see `study_text_save`.)
_TASK_PAUSED = {
    "task_paused": True,
    "user_message": "The session is paused — the session administrator will start the "
    "clock again when you are ready.",
}


async def _end_task_by_timeout(session: dict) -> dict:
    """Submit the latest draft as the text and move `active →
    post_session`. Idempotent: the state guard in `advance_session_state`
    means a concurrent FINISH or a second timeout call changes nothing,
    and the session is returned as it then is."""
    reg = get_registry()
    con = reg.platform_con()
    with reg.platform_lock:
        updated = pdb.advance_session_state(con, session["id"], "post_session")
    if updated is None:
        return pdb.find_study_session(con, session["id"]) or session

    handle = reg.get_handle(session["base_id"])
    async with handle.lock:
        latest = study_text.latest_snapshot(handle.state.base.con)
        content = latest["content"] if latest else ""
        snapshot = study_text.save_snapshot(
            handle.state.base.con, content, trigger="timeout", actor_id=session["actor_id"]
        )
    token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
    with reg.platform_lock:
        if pdb.find_study_text_for_session(con, session["id"]) is None:
            text_id = pdb.create_study_text(
                con,
                session_id=session["id"],
                actor_id=session["actor_id"],
                condition=session["condition"],
                topic_title=token.get("topic_title", ""),
                content=content,
                word_count=snapshot["word_count"],
                active_elapsed_seconds=_task_limit_seconds(session),
                submitted_by="timeout",
            )
        else:
            text_id = None
    with reg.platform_lock:
        pdb.create_session_deviation(
            con,
            session_id=session["id"],
            kind="timed_out",
            note="ended by the clock at the task length"
            + ("; the text was empty" if not content.strip() else ""),
            logged_by=None,
        )
    logger.warning(
        "Study task ended by the clock: session=%d condition=%s topic=%r words=%d text_id=%s%s",
        session["id"],
        session["condition"],
        token.get("topic_title", ""),
        snapshot["word_count"],
        text_id,
        " — THE TEXT IS EMPTY" if not content.strip() else "",
    )
    return updated


def _study_session_for_base(con, name: str) -> dict | None:
    """The study session a base is the record of — its practice base
    (`practice-{session_id}`, owned by the session's own actor) or its
    task base — or None for an ordinary dialectic. Found by what makes it
    a study session (the token), never by "the newest session on this
    base". Lives in `pdb.study_session_for_base`; kept here by name for
    the routes."""
    return pdb.study_session_for_base(con, name)


def _study_of_session(con, session: dict | None) -> dict | None:
    """The study config a study session belongs to (through its token),
    or None."""
    if not session or not session.get("study_token"):
        return None
    token = pdb.find_participant_token(con, session["study_token"])
    if token is None or not token.get("study_id"):
        return None
    return pdb.find_study_config(con, token["study_id"])


def _is_development_record(con, session: dict | None) -> bool:
    """Whether a study session's record belongs to a development study —
    the team's own tuning material, which the Dialectics tab may open
    (docs/data-access.md, policy version 3). A real study's record is
    never opened in the application."""
    study = _study_of_session(con, session)
    return bool(study and study.get("development"))


def _refuse_study_record_deletion(name: str) -> None:
    """A study session's practice and task bases are research records:
    nobody deletes them through the API, their participant included."""
    if _study_session_for_base(get_registry().platform_con(), name) is not None:
        logger.warning("Refused: deletion of study record %r", name)
        raise HTTPException(
            409, {"user_message": "This is a study session's record and can't be deleted."}
        )


def _refuse_if_closed(name: str, actor: dict) -> None:
    """A study base accepts changes only while its session is on it, and
    only from that session's own participant: the practice base during
    the tutorial, the task base during the task and before the task
    length. After that the record is closed — the archived base is the
    state at submission and is never edited, by anyone."""
    con = get_registry().platform_con()
    session = _study_session_for_base(con, name)
    if session is None:
        return
    if session["actor_id"] != actor["id"]:
        # Belt and braces — the ownership check has already refused this.
        logger.warning(
            "Refused: actor %s (%s) tried to change study record %r of session %s",
            actor.get("id"),
            actor.get("kind"),
            name,
            session["id"],
        )
        raise HTTPException(404, f"Dialectic '{name}' not found")
    open_state = "tutorial" if name.startswith("practice-") else "active"
    if session["state"] != open_state:
        raise HTTPException(409, _RECORD_CLOSED)
    if open_state == "active" and _time_is_up(session):
        raise HTTPException(409, _TASK_ENDED)
    if open_state == "active" and _is_paused(session):
        raise HTTPException(409, _TASK_PAUSED)


def _study_working_base(session: dict) -> str:
    """The base a participant's writing belongs to right now: the
    practice base during the tutorial, the task base during the task."""
    if session["state"] == "tutorial":
        return f"practice-{session['id']}"
    if session["state"] == "active" and session.get("base_id"):
        return session["base_id"]
    raise HTTPException(
        409,
        {
            "current_state": session["state"],
            "user_message": "There is no text to work on at this point in the session.",
        },
    )


def _live_study_session(actor: dict) -> dict:
    session = pdb.find_live_session_for_actor(get_registry().platform_con(), actor["id"])
    if session is None:
        raise HTTPException(404, "No active study session for this participant")
    return session


@app.get("/api/study/session/text")
async def study_text_get(actor: dict = Depends(auth.current_actor)):
    """The participant's latest saved draft for the base they are
    working in (empty if they haven't written anything yet), and the
    draft the model last read (None before the dialogue): the page
    compares the two to say when a change has not been read."""
    session = _live_study_session(actor)
    return await _read_text(get_registry().get_handle(_study_working_base(session)))


async def _read_text(handle) -> dict:
    async with handle.lock:
        latest = study_text.latest_snapshot(handle.state.base.con)
        read = study_text.last_read(handle.state.base.con)
    return {
        "read_content": read["content"] if read else None,
        "content": latest["content"] if latest else "",
        "word_count": latest["word_count"] if latest else 0,
        "saved_at": latest["at_utc"] if latest else None,
    }


@app.put("/api/study/session/text")
async def study_text_save(req: StudyTextRequest, actor: dict = Depends(auth.current_actor)):
    """Autosave. Appends a snapshot to the working base's draft history
    (identical consecutive content is not re-stored).

    Async + the per-base lock so a save can never land inside an
    opponent turn's transaction on the same DuckDB connection — a
    rolled-back turn would otherwise take the snapshot with it."""
    _check_autosave_trigger(req)
    session = _live_study_session(actor)
    if _time_is_up(session):
        raise HTTPException(409, _TASK_ENDED)
    # Deliberately not refused while the clock is paused: the page locks
    # the editor as soon as it learns of the pause, and what was typed
    # before that must not be lost. Each snapshot carries its time, so
    # writing during a pause would show in the record.
    return await _save_text(get_registry().get_handle(_study_working_base(session)), req, actor)


def _check_autosave_trigger(req: StudyTextRequest) -> None:
    if req.trigger not in ("autosave", "blur", "paste"):
        raise HTTPException(400, "trigger must be 'autosave', 'blur' or 'paste'")


async def _save_text(handle, req: StudyTextRequest, actor: dict) -> dict:
    try:
        async with handle.lock:
            return study_text.save_snapshot(
                handle.state.base.con, req.content, trigger=req.trigger, actor_id=actor["id"]
            )
    except ValueError as e:
        raise HTTPException(413, {"user_message": str(e)}) from None


# Working bases whose first draft is with the model right now.
_opening_dialogue: set[str] = set()

_POSITUM_REQUIRED = {
    "positum_required": True,
    "user_message": "Write a first draft of your introduction first — the conversation "
    "starts from it.",
}


@app.post("/api/study/session/positum")
async def study_positum(actor: dict = Depends(auth.current_actor)):
    """Begin the dialogue from the draft as saved: the participant's
    first draft is the positum (design-notes/text-as-positum.md). The
    latest saved text must meet the minimum; it is stored as a `positum`
    snapshot and sent as the opening turn — the opponent extracts the
    initial position from it, the baseline assistant reads it. Refused
    after the task length like any change, and once the model has answered:
    a failed call opened nothing, so the participant presses the button
    again. One opening at a time — a second press while the first is with
    the model would open the dialogue twice."""
    session = _live_study_session(actor)
    if _time_is_up(session):
        raise HTTPException(409, _TASK_ENDED)
    if _is_paused(session):
        raise HTTPException(409, _TASK_PAUSED)
    name = _study_working_base(session)
    result = await _open_dialogue(
        name,
        actor,
        tutorial=session["state"] == "tutorial",
        is_baseline=_is_baseline_for_actor_and_base(actor["id"], name),
        session_id=session["id"],
    )
    return {**result, "session": _study_session_payload(session)}


async def _open_dialogue(
    name: str, actor: dict, *, tutorial: bool, is_baseline: bool, session_id: int | None
) -> dict:
    """Send the draft as saved as the opening turn: what *Begin dialogue*
    does, in a study session and in a dialectic of one's own alike. The
    caller has checked that this person may, now."""
    with get_registry().hold(name) as handle:
        async with handle.lock:
            con = handle.state.base.con
            if study_text.positum_snapshot(con) is not None:
                raise HTTPException(
                    409,
                    {
                        # The page asks for the conversation again: its
                        # first press was answered, but not to this page.
                        "already_begun": True,
                        "user_message": "The conversation has already begun from your draft.",
                    },
                )
            if name in _opening_dialogue:
                raise HTTPException(
                    409,
                    {
                        "user_message": "The AI is still reading your draft — please try "
                        "again in a moment."
                    },
                )
            latest = study_text.latest_snapshot(con)
            content = latest["content"] if latest else ""
            if not study_text.positum_ready(content, tutorial=tutorial):
                m = study_text.positum_minimum(tutorial=tutorial)
                raise HTTPException(
                    422,
                    {
                        "positum_short": True,
                        "user_message": f"Write a little more first — at least {m['words']} words "
                        f"or {m['sentences']} sentences — so the conversation has a position "
                        "to start from.",
                    },
                )
            snapshot = study_text.save_snapshot(
                con, content, trigger="positum", actor_id=actor["id"]
            )
            _opening_dialogue.add(name)
        logger.info(
            "Positum: session=%s base=%r words=%d condition=%s",
            session_id if session_id is not None else "-",
            name,
            snapshot["word_count"],
            "baseline" if is_baseline else "elenchus",
        )
        try:
            return await _send_message_held(
                handle,
                name,
                MessageRequest(message=content),
                actor,
                is_baseline,
                draft=content,
                previous_draft=None,
                positum=True,
                draft_snapshot_id=snapshot["id"],
            )
        finally:
            _opening_dialogue.discard(name)


@app.post("/api/study/session/text/events")
async def study_text_events(req: EditorEventsRequest, actor: dict = Depends(auth.current_actor)):
    """Editor events the snapshots can't show — a paste (length only),
    a soft timer warning being displayed."""
    session = _live_study_session(actor)
    if _time_is_up(session):
        raise HTTPException(409, _TASK_ENDED)
    return await _record_editor_events(
        get_registry().get_handle(_study_working_base(session)), req, actor
    )


async def _record_editor_events(handle, req: EditorEventsRequest, actor: dict) -> dict:
    async with handle.lock:
        stored = study_text.record_editor_events(
            handle.state.base.con, req.events, actor_id=actor["id"]
        )
    return {"stored": stored}


@app.post("/api/study/session/finish")
async def study_finish(req: StudyTextRequest, actor: dict = Depends(auth.current_actor)):
    """End the main task: submit the text and move `active →
    post_session`. The text is the study's judged artifact, so the task
    can't be finished without one."""
    reg = get_registry()
    con = reg.platform_con()
    session = _live_study_session(actor)
    if session["state"] != "active" or not session.get("base_id"):
        raise HTTPException(
            400,
            {
                "current_state": session["state"],
                "user_message": "The task can only be finished while it is in progress.",
            },
        )
    if _time_is_up(session):
        # The clock ended the task before this arrived: what counts is the
        # last saved draft, not what the page sent afterwards.
        return _study_session_payload(await _end_task_by_timeout(session))
    if _is_paused(session):
        raise HTTPException(409, _TASK_PAUSED)
    content = req.content.strip()
    if not content:
        raise HTTPException(
            400,
            {"user_message": "Your text is empty — please write your introduction first."},
        )

    handle = reg.get_handle(session["base_id"])
    try:
        async with handle.lock:
            snapshot = study_text.save_snapshot(
                handle.state.base.con, content, trigger="submit", actor_id=actor["id"]
            )
            read = study_text.last_read(handle.state.base.con)
    except ValueError as e:
        raise HTTPException(413, {"user_message": str(e)}) from None

    token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
    # Time on the task — pauses and time given back are not counted.
    elapsed = _task_clock(session)["state_elapsed_seconds"]
    with reg.platform_lock:
        text_id = pdb.create_study_text(
            con,
            session_id=session["id"],
            actor_id=actor["id"],
            condition=session["condition"],
            topic_title=token.get("topic_title", ""),
            content=content,
            word_count=snapshot["word_count"],
            active_elapsed_seconds=elapsed,
        )
        updated = pdb.advance_session_state(con, session["id"], "post_session")
    if updated is None:
        raise HTTPException(409, "Session state changed concurrently — reload and retry")
    logger.info(
        "Study text submitted: session=%d condition=%s topic=%r words=%d elapsed_s=%s text_id=%s "
        "read_by_model=%s",
        session["id"],
        session["condition"],
        token.get("topic_title", ""),
        snapshot["word_count"],
        elapsed,
        text_id,
        # False: the last changes were never discussed (the page said so
        # before they finished) and the recorded position may differ.
        read is not None and study_text.same_text(read["content"], content),
    )
    return _study_session_payload(updated)


@app.post("/api/study/session/advance")
def study_session_advance(
    req: AdvanceSessionRequest,
    actor: dict = Depends(auth.current_actor),
):
    """Move the participant forward in the state machine. Validates
    the requested transition against `study_flow.ALLOWED_TRANSITIONS`;
    rejects with 400 on an invalid move."""
    reg = get_registry()
    session = pdb.find_live_session_for_actor(reg.platform_con(), actor["id"])
    if session is None:
        raise HTTPException(404, "No active study session for this participant")
    # Leaving the task goes through `finish`, which takes the text with
    # it. Without this guard a client could skip to the questionnaires
    # and leave the session with nothing for the judges to rate.
    if (
        req.to_state == "post_session"
        and pdb.find_study_text_for_session(reg.platform_con(), session["id"]) is None
    ):
        raise HTTPException(
            status_code=400,
            detail={
                "current_state": session["state"],
                "requested_state": req.to_state,
                "user_message": "Please submit your text to finish the task.",
            },
        )

    with reg.platform_lock:
        updated = pdb.advance_session_state(reg.platform_con(), session["id"], req.to_state)
    if updated is None:
        # find_study_session would have failed already if the session
        # vanished; the only other reason is invalid transition.
        raise HTTPException(
            status_code=400,
            detail={
                "current_state": session["state"],
                "requested_state": req.to_state,
                "user_message": (
                    f"Can't move from '{session['state']}' to '{req.to_state}' — please try again."
                ),
            },
        )
    if updated["state"] in ("complete", "interrupted", "expired"):
        # Their last session has ended: their own material is now theirs
        # to look over before anything is released (material_review.py).
        _open_review_if_due(_participant_of_session(reg.platform_con(), updated))
    return _study_session_payload(updated)


def _create_study_base(reg, actor_id: int, base_name: str, topic: str) -> str:
    """Create + register a base for the study flow. Returns the base
    name. 409s if a base with that name already exists (e.g. a
    double-clicked button) — the caller treats that as already-done."""
    con = reg.platform_con()
    if pdb.find_base(con, base_name) is not None:
        return base_name  # idempotent — already created by an earlier click
    path = reg.db_path(base_name, actor_id=actor_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    state = DialecticalState.create(path, topic)
    reg.put(base_name, state)
    with reg.platform_lock:
        pdb.create_base(con, base_id=base_name, name=topic, owner_id=actor_id)
    return base_name


@app.post("/api/study/session/begin-tutorial")
def study_begin_tutorial(actor: dict = Depends(auth.current_actor)):
    """Briefing → tutorial. Creates the participant's practice base
    (`practice-{session_id}`) so the tutorial uses the real interface
    on a throwaway warm-up topic. The practice base is NOT attached
    to the session — only the task base is — but the baseline-routing
    predicate recognizes the naming convention so baseline-condition
    participants practice in their actual condition."""
    reg = get_registry()
    session = pdb.find_live_session_for_actor(reg.platform_con(), actor["id"])
    if session is None:
        raise HTTPException(404, "No active study session for this participant")
    if session["state"] != "briefing":
        raise HTTPException(
            400,
            {
                "current_state": session["state"],
                "user_message": "The tutorial can only start from the briefing screen.",
            },
        )
    base_name = _create_study_base(
        reg, actor["id"], f"practice-{session['id']}", PRACTICE_TOPIC_TITLE
    )
    with reg.platform_lock:
        updated = pdb.advance_session_state(reg.platform_con(), session["id"], "tutorial")
    if updated is None:
        raise HTTPException(409, "Session state changed concurrently — reload and retry")
    return {**_study_session_payload(updated), "practice_base_id": base_name}


@app.post("/api/study/session/begin-task")
def study_begin_task(actor: dict = Depends(auth.current_actor)):
    """Tutorial → active. Creates the task base (`task-{session_id}`),
    attaches it to the session (this is what the export and the
    baseline router key on), and advances the state."""
    reg = get_registry()
    con = reg.platform_con()
    session = pdb.find_live_session_for_actor(con, actor["id"])
    if session is None:
        raise HTTPException(404, "No active study session for this participant")
    if session["state"] != "tutorial":
        raise HTTPException(
            400,
            {
                "current_state": session["state"],
                "user_message": "The task can only start from the tutorial screen.",
            },
        )
    # The base is named after the participant's topic, which is how the
    # Elenchus opponent learns it ("Topic: ..." heads the state it is
    # shown) and what the baseline assistant is told.
    token = pdb.find_participant_token(con, session.get("study_token") or "") or {}
    base_name = _create_study_base(
        reg, actor["id"], f"task-{session['id']}", token.get("topic_title") or "Study task"
    )
    with reg.platform_lock:
        pdb.attach_base_to_session(con, session["id"], base_name)
        updated = pdb.advance_session_state(con, session["id"], "active")
    if updated is None:
        raise HTTPException(409, "Session state changed concurrently — reload and retry")
    return {**_study_session_payload(updated), "task_base_id": base_name}


def _participant_token_message(existing: dict) -> str:
    """Map a non-consumable token's status to a friendly message."""
    status = existing.get("status")
    if status == "voided":
        return "This study link has been cancelled. Please contact the researcher."
    if status == "expired":
        return "This study link has expired. Please contact the researcher."
    if status in ("active", "complete") or existing.get("used_at"):
        return "This study link has already been used."
    # Within scheduled window check failed.
    return (
        "This study link can't be used right now — it may be outside its "
        "scheduled window. Please check the time, or contact the researcher."
    )


# ─── Existing routes follow ──────────────────────────────────────────


def _settings_payload() -> dict:
    """Current LLM settings for the admin UI. Never includes the key value;
    `has_api_key` reports whether one is configured, `key_persisted` whether
    it survives a restart, and `persistence_available` whether a master key
    is set so the key *can* be persisted."""
    con = get_registry().platform_con()
    return {
        "model": opponent.model,
        "base_url": opponent.base_url or "",
        "protocol": opponent.protocol,
        "has_api_key": opponent._has_api_key,
        "key_persisted": pdb.get_setting(con, _S_API_KEY_ENC) is not None,
        "persistence_available": secretbox.is_available(),
    }


@app.get("/api/settings")
def get_settings(actor: dict = Depends(auth.require_admin)):
    """Return current LLM settings (admin only; never exposes the key)."""
    return _settings_payload()


@app.put("/api/settings")
def update_settings(req: SettingsUpdate, actor: dict = Depends(auth.require_admin)):
    """Update LLM settings at runtime (admin only). Reconfigures the live
    opponent and persists the change: non-secret values in plaintext, the
    API key Fernet-encrypted (when a master key is configured)."""
    opponent.reconfigure(
        model=req.model,
        api_key=req.api_key,
        base_url=req.base_url,
        protocol=req.protocol,
    )
    _check_temperature()
    key_persisted = _persist_llm_settings(
        model=req.model,
        base_url=req.base_url,
        protocol=req.protocol,
        api_key=req.api_key,
    )
    logger.info(
        "Settings updated by admin id=%s: model=%s, base_url=%s, api_key_provided=%s, key_persisted=%s",
        actor["id"],
        req.model,
        req.base_url,
        bool(req.api_key),
        key_persisted,
    )
    return _settings_payload()


# The name of a dialectic is the name of its file, and of the folder in its
# records download, which adds a prefix and the time. A file name is at most
# 255 bytes (a letter is one byte in English, two in Greek, three in Chinese);
# past that the file was half made and the name could not be used again.
_NAME_MAX_BYTES = 200
_NAME_TOO_LONG = {
    "name_too_long": True,
    "user_message": "That name is too long. Give the topic a shorter one: what you want "
    "to say about it goes in your text.",
}


def _attachment(filename: str) -> dict:
    """The header that names a download. A header carries Latin letters
    only, so a name with any others is sent in the encoded form beside a
    plain one (RFC 6266), and a browser takes the encoded one."""
    plain = "".join(c if " " <= c <= "~" and c not in '"\\' else "_" for c in filename)
    value = f'attachment; filename="{plain}"'
    if plain != filename:
        value += f"; filename*=UTF-8''{quote(filename, safe='')}"
    return {"Content-Disposition": value}


@app.post("/api/dialectics")
def create_dialectic(req: CreateRequest, actor: dict = Depends(auth.current_actor)):
    """Create a new dialectic owned by the current actor.

    Registers the new base in `platform.bases` with `owner_id =
    actor.id` so subsequent routes can verify ownership. The file
    lives at ``{DATA_DIR}/bases/{actor_id}/{name}.duckdb`` — one
    directory per actor scopes file-level access naturally.
    """
    name = req.name.strip()
    if not name:
        raise HTTPException(400, "Name required")
    reg = get_registry()
    # Resolve the actor-scoped path explicitly; we know the owner here
    # so we don't need the platform-DB roundtrip the no-arg form does.
    if len(sanitize_base_name(name).encode()) > _NAME_MAX_BYTES:
        logger.info("Dialectic not created: a name of %d characters is too long", len(name))
        raise HTTPException(422, _NAME_TOO_LONG)
    path = reg.db_path(name, actor_id=actor["id"])
    if os.path.exists(path):
        raise HTTPException(409, f"Dialectic '{name}' already exists")

    # Sanity-check that no `bases` row exists either (covers the case
    # where the file was deleted out-of-band but the row remained).
    if pdb.find_base(reg.platform_con(), name) is not None:
        raise HTTPException(409, f"Dialectic '{name}' is already registered")

    # Ensure the per-actor directory exists before DialecticalState.create
    # tries to write the file.
    os.makedirs(os.path.dirname(path), exist_ok=True)
    topic = req.topic or name
    state = DialecticalState.create(path, topic)
    reg.put(name, state)
    with reg.platform_lock:
        pdb.create_base(
            reg.platform_con(),
            base_id=name,
            name=topic,
            owner_id=actor["id"],
        )
        # Open a working session over the new base so the session-keyed
        # API (`/api/sessions/{id}/...`) can address it. The base name
        # stays the internal/storage key; the session id is the public
        # handle.
        session_id = pdb.create_session(reg.platform_con(), actor_id=actor["id"], base_id=name)
    return {"name": name, "session_id": session_id, "state": state.to_dict()}


@app.get("/api/dialectics")
def list_dialectics(actor: dict = Depends(auth.current_actor)):
    """List the current actor's own dialectics — for an admin too. A
    legacy flat-layout file with no `bases` row has no owner and is
    listed for nobody; the consistency check reports it and
    `elenchus migrate-legacy` registers it."""
    reg = get_registry()
    rows = pdb.list_bases_for_actor(reg.platform_con(), actor["id"])
    basenames = [r["id"] for r in rows]
    looked_at = content_access.summary_by_base(reg.platform_con())

    result = []
    for basename in basenames:
        try:
            s = _get_state(basename)
            d = s.to_dict()
            result.append(
                {
                    "name": basename,
                    "topic": d["name"],
                    "commitments": len(d["commitments"]),
                    "denials": len(d["denials"]),
                    "tensions": len(d["tensions"]) + len(d["queued_tensions"]),
                    "implications": len(d["implications"]),
                    "looked_at": _owner_looked_at(looked_at.get(basename)),
                }
            )
        except Exception:
            logger.debug("Failed to open dialectic '%s'", basename)
            result.append(
                {
                    "name": basename,
                    "topic": basename,
                    "commitments": 0,
                    "denials": 0,
                    "tensions": 0,
                    "implications": 0,
                    "looked_at": _owner_looked_at(looked_at.get(basename)),
                }
            )
    return result


def _owner_looked_at(summary: dict | None) -> dict | None:
    """What the owner is told in a list: how often an administrator
    fetched this dialectic's content and when last — never by whom or
    why in the list; the dialectic's own access notes say who."""
    if not summary:
        return None
    return {"count": summary["count"], "last_at_utc": summary["last_at_utc"]}


@app.get("/api/dialectics/{name}/access")
def owner_access_notes(name: str, actor: dict = Depends(auth.current_actor)):
    """When an administrator looked at one of the caller's **own**
    dialectics: the time, what they fetched, who, and what it was for
    (the category, not the sentence — that may name a third party and
    stays with the administrators). Policy version 5."""
    _authorize_base_access(name, actor)
    con = get_registry().platform_con()
    return {
        "name": name,
        "entries": content_access.entries_for_owner(con, name),
        "policy_url": notice.POLICY_URL,
    }


@app.get("/api/dialectics/{name}")
def get_dialectic(name: str, actor: dict = Depends(auth.current_actor)):
    """Get the current state of a dialectic, including conversation history."""
    state = _authorize_and_get_state(name, actor)
    result = state.to_dict()
    result["conversation"] = _conversation_with_readings(state)
    result["text"] = _own_text_status(name, state)
    return result


# ── The text of a dialectic of one's own ─────────────────────────────
#
# A dialectic outside a study is worked on as one in the study's Elenchus
# condition is (design-notes/text-as-positum.md): it opens from a first
# draft, which stays beside the conversation and is read at every turn.
# These are the study's text routes, on the dialectic instead of on a
# session, and so without what belongs to a session: its clock, its pause
# and its end.

_TEXT_IS_THE_SESSIONS = {
    "study_record": True,
    "user_message": "This text belongs to a study session. It is changed there and nowhere else.",
}
_NO_TEXT = {
    "conversation_only": True,
    "user_message": "This topic began as a conversation and has no text beside it.",
}


def _own_text_status(name: str, state) -> dict | None:
    """`positum_done` and `positum_min`, as a study session's payload
    has them, or None where there is no text to show: a study record
    (its session says), and a dialectic that began as a conversation —
    before there was a text, or through the API."""
    if _study_session_for_base(get_registry().platform_con(), name) is not None:
        return None
    if study_text.conversation_only(state.base.con):
        return None
    return {
        "positum_done": study_text.positum_snapshot(state.base.con) is not None,
        "positum_min": study_text.positum_minimum(tutorial=False),
    }


def _check_own_text(name: str, actor: dict) -> None:
    """The caller's own dialectic, not a study record, and one with a text."""
    _authorize_base_access(name, actor)
    state = _get_state(name)  # 404 / 422 for a missing or corrupt file
    if _study_session_for_base(get_registry().platform_con(), name) is not None:
        raise HTTPException(409, _TEXT_IS_THE_SESSIONS)
    if study_text.conversation_only(state.base.con):
        raise HTTPException(409, _NO_TEXT)


@app.get("/api/dialectics/{name}/text")
async def dialectic_text_get(name: str, actor: dict = Depends(auth.current_actor)):
    """The latest saved draft, and the draft the model last read (None
    before the dialogue)."""
    _check_own_text(name, actor)
    with get_registry().hold(name) as handle:
        return await _read_text(handle)


@app.put("/api/dialectics/{name}/text")
async def dialectic_text_save(
    name: str, req: StudyTextRequest, actor: dict = Depends(auth.current_actor)
):
    """Autosave: appends to the draft history, as in a study session."""
    _check_autosave_trigger(req)
    _check_own_text(name, actor)
    with get_registry().hold(name) as handle:
        return await _save_text(handle, req, actor)


@app.post("/api/dialectics/{name}/text/events")
async def dialectic_text_events(
    name: str, req: EditorEventsRequest, actor: dict = Depends(auth.current_actor)
):
    """Editor events (a paste, by its length only)."""
    _check_own_text(name, actor)
    with get_registry().hold(name) as handle:
        return await _record_editor_events(handle, req, actor)


@app.post("/api/dialectics/{name}/positum")
async def dialectic_positum(name: str, actor: dict = Depends(auth.current_actor)):
    """Begin the dialogue from the draft as saved, under the study's rule
    for how much a first draft needs."""
    _check_own_text(name, actor)
    result = await _open_dialogue(name, actor, tutorial=False, is_baseline=False, session_id=None)
    return {**result, "text": _own_text_status(name, _get_state(name))}


def _conversation_with_readings(state) -> list[dict]:
    """The conversation as the page shows it — and under each reply what
    was read off the respondent's text on that turn, so a reload shows
    what the turn itself showed."""
    conversation = state.get_conversation(with_ids=True)
    found = {r.pop("conversation_id"): r for r in study_text.readings(state.base.con)}
    for message in conversation:
        reading = found.get(message.pop("id"))
        if reading:
            message["from_text"] = reading
    return conversation


@app.post("/api/dialectics/{name}/message")
async def send_message(
    name: str,
    req: MessageRequest,
    actor: dict = Depends(auth.current_actor),
):
    """
    Send a natural language message from the respondent.
    The opponent parses it, updates state, proposes tensions,
    and responds.

    Async because the LLM call dominates this route (5–30 s). Using
    `await opponent.async_respond(...)` frees the event loop to service
    other requests during the wait. The per-base async lock from the
    DBRegistry is passed through so concurrent writers on the same base
    serialize at the apply phase only — the LLM call itself runs without
    the lock so concurrent tabs don't freeze each other.
    """
    _authorize_base_access(name, actor)
    _get_state(name)  # 404 / 422 for a missing or corrupt file
    _refuse_if_closed(name, actor)

    # Sloan-condition routing: if the caller has an active study session
    # in the BASELINE condition bound to *this* base, dispatch to the
    # AI-as-tool free-form chat path. Everything else (regular users,
    # admins, and Elenchus-condition participants) uses the dialectic
    # opponent. The check is at message-time rather than at base-create
    # time because the session.condition is set when the token is
    # consumed, not when the base is created.
    is_baseline = _is_baseline_for_actor_and_base(actor["id"], name)

    # `hold` pins the handle for the whole turn: the state is used
    # after the LLM call, which runs without the per-base lock, and a
    # pinned handle is never closed by the registry's sweep.
    with get_registry().hold(name) as handle:
        draft_kwargs = _draft_for_turn(handle, name, actor)
        return await _send_message_held(handle, name, req, actor, is_baseline, **draft_kwargs)


def _draft_for_turn(handle, name: str, actor: dict) -> dict:
    """What a turn carries of the respondent's written text
    (design-notes/text-as-positum.md): the draft as last saved and the
    draft the model last read — at its last *answered* turn, so that an
    edit sent with a call that failed is still a change at the next one.
    Refuses a study turn before the dialogue has begun. A dialectic
    outside a study that did not begin from a draft — an older one, or
    one opened through the API — is a conversation alone and carries
    nothing."""
    bcon = handle.state.base.con
    if study_text.positum_snapshot(bcon) is None:
        if _study_session_for_base(get_registry().platform_con(), name) is None:
            return {}
        raise HTTPException(409, _POSITUM_REQUIRED)
    latest = study_text.latest_snapshot(bcon)
    previous = study_text.last_read(bcon)
    return {
        "draft": latest["content"] if latest else "",
        "previous_draft": previous["content"] if previous else None,
        "draft_snapshot_id": latest["id"] if latest else None,
    }


def _note_reply_structure(handle, name: str, turn: dict | None) -> None:
    """After an opponent turn: if its reply came back as prose only — no
    speech acts, no tensions recorded, no tension shown — say so in the
    journal and note it on the platform, where the roster and its to-do
    list read it (reply_structure.py). Never raises: the turn has been
    applied, and the person must get their reply."""
    if not turn or turn.get("parse_strategy") != reply_structure.PROSE_ONLY:
        return
    try:
        number = reply_structure.turn_number(handle.state.base.con, turn["id"])
        reg = get_registry()
        with reg.platform_lock:
            con = reg.platform_con()
            session = _study_session_for_base(con, name)
            reply_structure.note(
                con,
                base_id=name,
                turn_id=turn["id"],
                turn_number=number,
                session_id=session["id"] if session else None,
            )
        logger.warning(
            "Opponent turn %d of %r (turn_log #%d%s) came back as prose only: "
            "no speech acts or tensions recorded",
            number,
            name,
            turn["id"],
            f", session {session['id']}" if session else "",
        )
    except Exception:
        logger.exception("Could not note the prose-only turn %s of %r", turn.get("id"), name)


def _reading_of_turn(handle, name: str, turn: dict | None) -> dict | None:
    """What this turn read off the participant's text (study_text.readings),
    or None. Never raises: the turn has been applied, and the person must
    get their reply."""
    if not turn:
        return None
    try:
        for reading in study_text.readings(handle.state.base.con):
            if reading["turn_id"] == turn.get("id"):
                return reading
    except Exception:
        logger.exception("Could not read what turn %s of %r took from the text", turn, name)
    return None


async def _send_message_held(
    handle,
    name: str,
    req: MessageRequest,
    actor: dict,
    is_baseline: bool,
    *,
    draft: str | None = None,
    previous_draft: str | None = None,
    positum: bool = False,
    draft_snapshot_id: int | None = None,
) -> dict:
    draft_kwargs = {
        "draft": draft,
        "previous_draft": previous_draft,
        "positum": positum,
        "draft_snapshot_id": draft_snapshot_id,
    }
    try:
        if is_baseline:
            result = await opponent.async_baseline_respond(
                req.message,
                handle.state,
                lock=handle.lock,
                actor_id=actor["id"],
                base_id=name,
                action_context=req.context,
                **draft_kwargs,
            )
        else:
            result = await opponent.async_respond(
                req.message,
                handle.state,
                action_context=req.context,
                lock=handle.lock,
                actor_id=actor["id"],
                base_id=name,
                **draft_kwargs,
            )
            _note_reply_structure(handle, name, result.get("_turn"))
        reply = {
            "response": result.get("response", ""),
            "speech_acts": result.get("speech_acts", []),
            "new_tensions": result.get("new_tensions", []),
            "state": handle.state.to_dict(),
            "condition": "baseline" if is_baseline else "elenchus",
        }
        if draft is not None:
            # The draft the model has now read (the page compares it with
            # the editor) and, for the opponent, the changes to the
            # position it recorded from it.
            reply["text_read"] = draft
            reply["from_text"] = _reading_of_turn(handle, name, result.get("_turn"))
        return reply
    except LLMCallError as e:
        # The LLMClient already classified the failure, recorded
        # usage, and dispatched an alert. Surface the category to the
        # frontend in a structured body so the UI can show a
        # user-friendly message ("pausing — handling a technical
        # issue") keyed to the category instead of a raw stack trace.
        status = _http_status_for_chat_category(e.result.category)
        raise HTTPException(
            status_code=status,
            detail={
                "category": e.result.category.value,
                "attempts": e.result.attempts,
                "retry_after_s": e.result.retry_after_s,
                "user_message": _user_message_for_chat_result(e.result),
            },
        ) from e
    except Exception as e:
        logger.exception("Unhandled error in message route for base %r", name)
        raise HTTPException(500, f"Opponent error: {str(e)}") from e


@app.post("/api/dialectics/{name}/tensions/{tid}")
def resolve_tension(
    name: str,
    tid: int,
    req: TensionAction,
    actor: dict = Depends(auth.current_actor),
):
    """Accept or contest a tension directly (bypassing the oracle)."""
    state = _authorize_and_get_state(name, actor)
    _refuse_if_closed(name, actor)
    logger.info("Tension action: dialectic=%s, tension=#%d, action=%s", name, tid, req.action)
    # Phase 1 of the two-phase UI flow mutates state without the LLM;
    # the event context is what marks the change as a button press in
    # the capture log (the follow-up message is a separate turn).
    event = EventContext(source="ui", actor_id=actor["id"])
    if req.action == "accept":
        result = state.accept_tension(tid, event=event)
        if not result:
            raise HTTPException(404, f"Tension #{tid} not found or not open")
        logger.info("Tension #%d accepted in '%s' → material implication", tid, name)
        return {"accepted": result, "state": state.to_dict()}
    elif req.action == "contest":
        if not state.contest_tension(tid, event=event):
            raise HTTPException(404, f"Tension #{tid} not found or not open")
        logger.info("Tension #%d contested in '%s'", tid, name)
        return {"contested": tid, "state": state.to_dict()}
    else:
        raise HTTPException(400, "Action must be 'accept' or 'contest'")


@app.post("/api/dialectics/{name}/retract")
def retract(name: str, req: RetractRequest, actor: dict = Depends(auth.current_actor)):
    """Retract a proposition directly."""
    state = _authorize_and_get_state(name, actor)
    _refuse_if_closed(name, actor)
    logger.info("Retract: dialectic=%s, proposition=%r", name, req.proposition)
    state.retract_prop(req.proposition, event=EventContext(source="ui", actor_id=actor["id"]))
    return {"retracted": req.proposition, "state": state.to_dict()}


@app.post("/api/dialectics/{name}/derive")
def derive(name: str, req: DeriveRequest, actor: dict = Depends(auth.current_actor)):
    """Check derivability in the material base."""
    state = _authorize_and_get_state(name, actor)
    try:
        result = state.derive_with_trace(req.gamma, req.delta)
    except QuerySyntaxError as e:
        # A malformed query sentence (dangling connective, unclosed
        # `<...>` quote, ...) is the caller's error, not a 500. Only
        # that: any other ValueError from in here — pyNMMS rejecting an
        # atom this server built, say — is a server fault and must
        # surface as a 5xx, not be reported as the user's mistake.
        logger.warning(
            "Derive rejected: dialectic=%s, gamma=%r, delta=%r: %s", name, req.gamma, req.delta, e
        )
        raise HTTPException(422, str(e)) from None
    logger.info(
        "Derive: dialectic=%s, gamma=%r, delta=%r → %s",
        name,
        req.gamma,
        req.delta,
        result.derivable,
    )
    return {
        "gamma": req.gamma,
        "delta": req.delta,
        "derives": result.derivable,
        "trace": result.trace,
        "depth": result.depth_reached,
    }


@app.get("/api/dialectics/{name}/report")
def report(name: str, actor: dict = Depends(auth.current_actor)):
    """Get the material base report."""
    state = _authorize_and_get_state(name, actor)
    return {"report": state.base.report()}


@app.get("/api/dialectics/{name}/report.pdf")
def download_report_pdf(name: str, actor: dict = Depends(auth.current_actor)):
    """Generate and download a PDF report of the dialectic."""
    state = _authorize_and_get_state(name, actor)
    logger.info("Generating PDF report for dialectic '%s'", name)
    summary = opponent.generate_summary(state, actor_id=actor["id"], base_id=name)
    pdf_bytes = generate_pdf_report(state, summary)
    safe_name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in name)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers=_attachment(f"{safe_name} - Elenchus Report.pdf"),
    )


@app.delete("/api/dialectics/{name}")
def delete_dialectic(name: str, actor: dict = Depends(auth.current_actor)):
    """Delete one of the caller's own dialectics. Removes the per-base
    file, the registry cache entry, and the platform `bases` row. A study
    session's record is never deleted this way."""
    _authorize_base_access(name, actor)
    _refuse_study_record_deletion(name)
    if _delete_base(name):
        return {"deleted": name}
    raise HTTPException(404, f"Dialectic '{name}' not found")


def _delete_base(name: str) -> bool:
    """Remove a dialectic: the registry's handle, the per-base file and
    the platform `bases` row. Returns whether the file existed. The
    authorization — the owner, or an administrator under a logged reason
    — is the caller's; the study-record refusal is too."""
    reg = get_registry()
    reg.remove(name)  # idempotent
    path = reg.db_path(name)
    file_existed = os.path.exists(path)
    if file_existed:
        os.remove(path)
    with reg.platform_lock:
        pdb.delete_base(reg.platform_con(), name)
    return file_existed


def _records_response(filename: str, data: bytes) -> Response:
    return Response(
        content=data,
        media_type="application/gzip",
        headers=_attachment(filename),
    )


_STUDY_RECORD_FROM_THE_TEAM = {
    "study_record": True,
    "user_message": "This is a study session's record. It isn't downloaded through the "
    "application — ask the study team.",
}


@app.get("/api/dialectics/{name}/records")
def download_records(name: str, actor: dict = Depends(auth.current_actor)):
    """The raw records of one of the caller's **own** dialectics, as a
    tar.gz: state, transcript, turn log, state events, integrity report
    and a dump of the per-dialectic database. Your data, no questions
    asked. A study session's record is not handed out this way."""
    _authorize_base_access(name, actor)
    reg = get_registry()
    con = reg.platform_con()
    if _study_session_for_base(con, name) is not None:
        raise HTTPException(409, _STUDY_RECORD_FROM_THE_TEAM)
    _get_state(name)  # 404 / 422 for a missing or corrupt file
    filename, data = content_access.build_records_archive(
        reg, con, base=pdb.find_base(con, name), exported_by="owner"
    )
    logger.info("Records of dialectic %r downloaded by its owner (actor %s)", name, actor["id"])
    return _records_response(filename, data)


# ── Looking at a dialectic that isn't yours (admin) ──────────────────
#
# The owner's routes above have no staff bypass. What an administrator
# gets instead is this: a list of metadata, and — with a stated reason,
# read-only, every fetch logged — the content of one ordinary dialectic
# at a time (docs/data-access.md; content_access.py). Study records are
# refused: what a study session produced is in the study export.

_STUDY_RECORD_VIA_EXPORT = {
    "study_record": True,
    "user_message": "This is a study session's record. Staff don't open study records in "
    "the application — what the session produced is in the study export.",
}

# The `base_kind` an access-log row carries for a development study's
# record (platform migration 0024): opened under a reason like an
# ordinary dialectic, but the log says what it was.
DEVELOPMENT_RECORD_KIND = "study_dev"

_ADMIN_PDF_NOTE = (
    "*This copy was produced for an administrator's read-only view of the dialectic. "
    "It carries no analytical summary.*"
)


class ContentAccessRequest(BaseModel):
    """Body of the admin content routes. Either a `grant_id` still in
    its window, or a `category` and `reason` to open one."""

    model_config = ConfigDict(extra="forbid")

    base_id: str
    grant_id: int | None = None
    category: str | None = None
    reason: str | None = None


def _grant_public(grant: dict | None) -> dict | None:
    if grant is None:
        return None
    return {
        "grant_id": grant["id"],
        "expires_at_utc": content_access.iso(grant["expires_at_utc"]),
        "category": grant["category"],
        "category_label": content_access.CATEGORIES.get(grant["category"], grant["category"]),
        "reason": grant["reason"],
    }


def _admin_content_access(
    req: ContentAccessRequest, actor: dict, action: str
) -> tuple[dict, dict | None]:
    """Settle whether this administrator may fetch this dialectic's
    content, and record that they did. Returns `(base, grant)`; the grant
    is None for the administrator's own dialectic, which needs no reason
    and leaves no record. Study records are refused outright — except a
    development study's, which the team may open under a reason, logged
    with `base_kind` = 'study_dev'."""
    reg = get_registry()
    con = reg.platform_con()
    base = pdb.find_base(con, req.base_id)
    if base is None:
        raise HTTPException(404, {"user_message": "That dialectic no longer exists."})
    base_kind = "ordinary"
    study_session = _study_session_for_base(con, base["id"])
    if study_session is not None:
        if not _is_development_record(con, study_session):
            logger.warning(
                "Refused: actor %s asked for study record %r (%s)",
                actor["id"],
                base["id"],
                action,
            )
            raise HTTPException(409, _STUDY_RECORD_VIA_EXPORT)
        base_kind = DEVELOPMENT_RECORD_KIND
    if base["owner_id"] == actor["id"]:
        return base, None
    with reg.platform_lock:
        if req.grant_id is not None:
            grant = content_access.find_grant(
                con, req.grant_id, actor_id=actor["id"], base_id=base["id"]
            )
            if grant is None:
                raise HTTPException(
                    403,
                    {
                        "grant_expired": True,
                        "user_message": "The reason you gave has lapsed — give it again.",
                    },
                )
        else:
            try:
                category, reason = content_access.validate_reason(
                    req.category, req.reason, allowed=content_access.VIEW_CATEGORIES
                )
            except ValueError as e:
                raise HTTPException(422, {"user_message": str(e)}) from e
            grant = content_access.open_grant(
                con,
                actor_id=actor["id"],
                base_id=base["id"],
                owner_id=base["owner_id"],
                base_kind=base_kind,
                category=category,
                reason=reason,
            )
        content_access.record(con, grant=grant, action=action)
    return base, grant


@app.get("/api/admin/dialectics")
def admin_list_dialectics(actor: dict = Depends(auth.require_admin)):
    """Every dialectic on the platform as **metadata**: its name, whose it
    is, what kind, when it was last used, how much it has cost, whether
    it has been looked at. No content, and nothing derived from content —
    this list is searched and sorted in the dashboard, and a search over
    what people wrote would be reading it."""
    con = get_registry().platform_con()
    actors = {a["id"]: a for a in pdb.list_actors(con, include_deactivated=True)}
    created = pdb.bases_created_utc(con)
    activity = pdb.usage_activity_by_base(con)
    viewed = content_access.summary_by_base(con)
    development_studies = {c["study_id"] for c in pdb.list_study_configs(con) if c["development"]}
    out = []
    for base in pdb.list_bases(con):
        base_id = base["id"]
        study = _study_session_for_base(con, base_id)
        owner = actors.get(base["owner_id"]) or {}
        development = False
        if study is None:
            kind, study_info = "ordinary", None
            owner_out = {
                "id": base["owner_id"],
                "display_name": owner.get("display_name") or "",
                "email": owner.get("email") or "",
                "kind": owner.get("kind") or "",
            }
        else:
            kind = "study_practice" if base_id.startswith("practice-") else "study_task"
            token = pdb.find_participant_token(con, study.get("study_token") or "") or {}
            participant = (
                pdb.find_study_participant(con, token["participant_id"])
                if token.get("participant_id") is not None
                else None
            )
            code = participant["participant_code"] if participant else None
            development = token.get("study_id") in development_studies
            study_info = {
                "study_id": token.get("study_id"),
                "participant_code": code,
                "period": token.get("period"),
                "session_state": study.get("state"),
                # A development study's record may be opened; a real
                # study's never is.
                "development": development,
            }
            # The participant's code, not the name typed at enrolment.
            owner_out = {
                "id": base["owner_id"],
                "display_name": f"participant {code}" if code else "study participant",
                "email": "",
                "kind": "participant",
            }
        usage = pdb.total_cost_for_base(con, base_id)
        act = activity.get(base_id) or {}
        out.append(
            {
                "base_id": base_id,
                "name": base["name"],
                "kind": kind,
                "viewable": kind == "ordinary" or development,
                "mine": base["owner_id"] == actor["id"],
                "owner": owner_out,
                "study": study_info,
                "created_at_utc": content_access.iso(created.get(base_id)),
                "last_activity_at_utc": content_access.iso(act.get("last_at_utc")),
                "calls": usage["successful_calls"],
                "tokens": usage["prompt_tokens"] + usage["completion_tokens"],
                "cost_usd": usage["cost_usd"],
                "access": viewed.get(base_id),
            }
        )
    return {
        "dialectics": out,
        "categories": content_access.categories(allowed=content_access.VIEW_CATEGORIES),
        "delete_categories": content_access.categories(allowed=content_access.DELETE_CATEGORIES),
        "grant_minutes": content_access.GRANT_MINUTES,
        "reason_min_chars": content_access.REASON_MIN_CHARS,
    }


@app.post("/api/admin/dialectics/view")
def admin_view_dialectic(req: ContentAccessRequest, actor: dict = Depends(auth.require_admin)):
    """One ordinary dialectic, **read-only**: the position and the
    conversation, as its owner sees them. A POST because it writes — the
    access log — and carries the reason. Nothing here can change the
    dialectic."""
    base, grant = _admin_content_access(req, actor, "view")
    state = _get_state(base["id"])
    dialectic = state.to_dict()
    dialectic["conversation"] = state.get_conversation()
    dialectic["text"] = study_text.current_text(state.base.con)
    owner = pdb.find_actor_by_id(get_registry().platform_con(), base["owner_id"]) or {}
    return {
        "base_id": base["id"],
        "name": base["name"],
        "read_only": True,
        "mine": grant is None,
        "owner": {
            "display_name": owner.get("display_name") or "",
            "email": owner.get("email") or "",
        },
        "grant": _grant_public(grant),
        "dialectic": dialectic,
    }


@app.post("/api/admin/dialectics/report.pdf")
def admin_dialectic_pdf(req: ContentAccessRequest, actor: dict = Depends(auth.require_admin)):
    """The PDF of one ordinary dialectic for an administrator, under a
    grant. No model is called: the report carries no analytical summary,
    so looking costs nothing and writes nothing but the log."""
    base, _grant = _admin_content_access(req, actor, "pdf")
    state = _get_state(base["id"])
    pdf_bytes = generate_pdf_report(state, _ADMIN_PDF_NOTE)
    safe_name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in base["id"])
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers=_attachment(f"{safe_name} - Elenchus Report.pdf"),
    )


@app.post("/api/admin/dialectics/records")
def admin_dialectic_records(req: ContentAccessRequest, actor: dict = Depends(auth.require_admin)):
    """The raw records of one ordinary dialectic for an administrator,
    under a grant: the same archive its owner can download. For analysis
    this needs the owner's agreement, which the reason records."""
    base, _grant = _admin_content_access(req, actor, "records")
    _get_state(base["id"])
    reg = get_registry()
    filename, data = content_access.build_records_archive(
        reg, reg.platform_con(), base=base, exported_by="administrator"
    )
    return _records_response(filename, data)


class ContentDeleteRequest(BaseModel):
    """Body of `POST /api/admin/dialectics/delete`: a reason of its own
    (never a grant from a view), and the dialectic's name typed back."""

    model_config = ConfigDict(extra="forbid")

    base_id: str
    category: str | None = None
    reason: str | None = None
    confirm_name: str = ""


@app.post("/api/admin/dialectics/delete")
def admin_delete_dialectic(req: ContentDeleteRequest, actor: dict = Depends(auth.require_admin)):
    """Delete one **ordinary** dialectic that isn't yours — the one
    destructive act an administrator can take on someone else's work
    (docs/data-access.md, policy version 4). It needs its own reason
    from `DELETE_CATEGORIES`, the dialectic's exact name typed back, and
    it writes two log rows that outlive the dialectic: the grant and the
    deletion. A study record — a real study's or a development study's —
    is never deleted through the API. The administrator's own dialectic
    goes the owner's way: no reason, no row."""
    reg = get_registry()
    con = reg.platform_con()
    base = pdb.find_base(con, req.base_id)
    if base is None:
        raise HTTPException(404, {"user_message": "That dialectic no longer exists."})
    _refuse_study_record_deletion(base["id"])
    if req.confirm_name.strip() != base["name"]:
        raise HTTPException(
            422,
            {
                "user_message": "Type the dialectic's name exactly as it is shown, "
                "to confirm you mean this one."
            },
        )
    if base["owner_id"] == actor["id"]:
        _delete_base(base["id"])
        logger.info("Dialectic %r deleted by its owner (actor %s)", base["id"], actor["id"])
        return {"deleted": base["id"], "logged": False}
    try:
        category, reason = content_access.validate_reason(
            req.category, req.reason, allowed=content_access.DELETE_CATEGORIES
        )
    except ValueError as e:
        raise HTTPException(422, {"user_message": str(e)}) from e
    with reg.platform_lock:
        grant = content_access.open_grant(
            con,
            actor_id=actor["id"],
            base_id=base["id"],
            owner_id=base["owner_id"],
            category=category,
            reason=reason,
        )
    logger.warning(
        "Dialectic %r (owner %s) is being deleted by administrator %s: %s — %s",
        base["id"],
        base["owner_id"],
        actor["id"],
        category,
        reason,
    )
    _delete_base(base["id"])
    with reg.platform_lock:
        content_access.record(con, grant=grant, action=content_access.DELETE_ACTION)
    return {"deleted": base["id"], "logged": True}


# ── Research use of ordinary dialectics (docs/data-access.md § Research use) ──
#
# Only the dialectics of account holders whose research-use choice is on
# at the moment of export. The archive holds pseudonyms; the key is a
# separate, admin-only file, served the way a study's is.


def _data_dir() -> str:
    return os.path.dirname(get_registry().platform_path)


@app.get("/api/admin/research-exports")
def admin_list_research_exports(actor: dict = Depends(auth.require_admin)):
    """How many people have agreed and how many dialectics that covers,
    and the archives already made."""
    con = get_registry().platform_con()
    return {
        "opted_in": research_export.opted_in(con),
        "exports": research_export.list_exports(_data_dir()),
    }


@app.post("/api/admin/research-export")
def admin_build_research_export(actor: dict = Depends(auth.require_admin)):
    """Build the archive of every ordinary dialectic whose owner's
    research-use choice is on now. Each one is logged as a records fetch
    under *Owner agreed to analysis*, so its owner can see it happened."""
    reg = get_registry()
    con = reg.platform_con()
    if research_export.opted_in(con)["dialectics"] == 0:
        raise HTTPException(
            409,
            {
                "user_message": "Nobody has agreed to research use yet, so there is nothing to export."
            },
        )
    result = research_export.export_research(
        reg, con, data_dir=_data_dir(), exported_by=actor["id"]
    )
    return {
        "name": result["name"],
        "accounts": result["accounts"],
        "dialectics": len(result["dialectics"]),
        "skipped": result["skipped"],
        "exports": research_export.list_exports(_data_dir()),
    }


@app.get("/api/admin/research-exports/{name}")
def admin_download_research_export(name: str, actor: dict = Depends(auth.require_admin)):
    """Download one research archive. Pseudonyms only."""
    if name not in {e["name"] for e in research_export.list_exports(_data_dir())}:
        raise HTTPException(404, "No such research export")
    _audit_download(
        audit_log.EXPORT_DOWNLOADED,
        actor,
        name,
        kind="research",
        directory=research_export.exports_dir(_data_dir()),
    )
    logger.info("Research export downloaded: file=%s by actor=%d", name, actor["id"])
    return FileResponse(
        os.path.join(research_export.exports_dir(_data_dir()), name),
        media_type="application/gzip",
        filename=name,
    )


@app.get("/api/admin/research-exports/{name}/pseudonyms")
def admin_download_research_pseudonyms(name: str, actor: dict = Depends(auth.require_admin)):
    """The key from U-* pseudonyms back to accounts. Admin only; it must
    never travel with the archive."""
    match = next((e for e in research_export.list_exports(_data_dir()) if e["name"] == name), None)
    if match is None or not match["pseudonym_file"]:
        raise HTTPException(404, "No pseudonym map for this export")
    _audit_download(
        audit_log.KEY_DOWNLOADED,
        actor,
        match["pseudonym_file"],
        kind="research",
        directory=research_export.exports_dir(_data_dir()),
        for_export=name,
    )
    logger.warning(
        "Research export pseudonym map downloaded: file=%s by actor=%d", name, actor["id"]
    )
    return FileResponse(
        os.path.join(research_export.exports_dir(_data_dir()), match["pseudonym_file"]),
        media_type="application/json",
        filename=match["pseudonym_file"],
    )


@app.get("/api/admin/audit-log")
def admin_audit_log(
    limit: int = 100,
    group: str | None = None,
    before_id: int | None = None,
    actor: dict = Depends(auth.require_admin),
):
    """Who signed in, made or downloaded an export, downloaded a key from
    codes to names, looked at the participant register, or uploaded a
    file — and when (`audit_log.py`). Newest first; `group` narrows it to
    one of the four kinds, `before_id` pages back. Reading it is not
    itself logged, and nothing here or anywhere changes a row."""
    con = get_registry().platform_con()
    try:
        entries = audit_log.list_entries(con, limit=limit, group=group, before_id=before_id)
    except ValueError as e:
        raise HTTPException(422, detail={"user_message": str(e)}) from None
    return {
        "entries": entries,
        **audit_log.summary(con),
        "view_window_minutes": audit_log.VIEW_WINDOW_MINUTES,
    }


@app.get("/api/admin/access-log")
def admin_access_log(limit: int = 200, actor: dict = Depends(auth.require_admin)):
    """Every time someone other than its owner fetched a dialectic's
    content: who, which, whose, what for, when. Newest first."""
    con = get_registry().platform_con()
    return {
        "entries": content_access.list_log(con, limit=limit),
        "grant_minutes": content_access.GRANT_MINUTES,
    }


# ── Session-keyed API (primary) ──────────────────────────────────────
#
# These are the going-forward routes: a dialectic is addressed by a
# numeric session id rather than its human-readable name. Each route is
# a thin adapter — it resolves `session_id → base name` (with the same
# ownership/404 check) and delegates to the existing name-keyed handler,
# so there is exactly one copy of the message/tension/derive/etc. logic.
# The `/api/dialectics/{name}/...` routes are retained as a compatibility
# alias (the constrained study-participant flow and existing clients
# still use them). See docs/session-api-migration.md.


@app.post("/api/sessions")
def create_session_route(req: CreateRequest, actor: dict = Depends(auth.current_actor)):
    """Create a dialectic and open a session over it. Returns the same
    body as `POST /api/dialectics`, including `session_id`."""
    return create_dialectic(req, actor)


@app.get("/api/sessions")
def list_sessions_route(actor: dict = Depends(auth.current_actor)):
    """List the current actor's own sessions — for an admin too — each
    with its base name + position counts. One of the actor's own bases
    that predates session-keying gets a session opened lazily here, so it
    surfaces with a stable id. Nothing is ever created for a base the
    actor doesn't own: this route used to open a session of the admin's
    on every base in the platform, and those rows are how archived study
    bases came unfrozen (see `pdb.find_session_by_base`)."""
    reg = get_registry()
    con = reg.platform_con()
    bases = [r["id"] for r in pdb.list_bases_for_actor(con, actor["id"])]
    looked_at = content_access.summary_by_base(con)

    existing = {
        s["base_id"]: s["id"]
        for s in pdb.list_sessions_for_actor(con, actor["id"], status=None)
        if s.get("base_id")
    }
    result = []
    for base_id in bases:
        sid = existing.get(base_id)
        if sid is None:
            with reg.platform_lock:
                sid = pdb.create_session(con, actor_id=actor["id"], base_id=base_id)
            existing[base_id] = sid
        try:
            d = _get_state(base_id).to_dict()
            counts = {
                "topic": d["name"],
                "commitments": len(d["commitments"]),
                "denials": len(d["denials"]),
                "tensions": len(d["tensions"]) + len(d["queued_tensions"]),
                "implications": len(d["implications"]),
            }
        except Exception:
            logger.debug("Failed to open dialectic '%s' for session list", base_id)
            counts = {
                "topic": base_id,
                "commitments": 0,
                "denials": 0,
                "tensions": 0,
                "implications": 0,
            }
        result.append(
            {
                "session_id": sid,
                "name": base_id,
                **counts,
                "looked_at": _owner_looked_at(looked_at.get(base_id)),
            }
        )
    return result


@app.get("/api/sessions/{session_id}")
def get_session_route(session_id: int, actor: dict = Depends(auth.current_actor)):
    return get_dialectic(_resolve_session_base(session_id, actor), actor)


@app.post("/api/sessions/{session_id}/message")
async def session_message_route(
    session_id: int, req: MessageRequest, actor: dict = Depends(auth.current_actor)
):
    return await send_message(_resolve_session_base(session_id, actor), req, actor)


@app.get("/api/sessions/{session_id}/text")
async def session_text_get_route(session_id: int, actor: dict = Depends(auth.current_actor)):
    return await dialectic_text_get(_resolve_session_base(session_id, actor), actor)


@app.put("/api/sessions/{session_id}/text")
async def session_text_save_route(
    session_id: int, req: StudyTextRequest, actor: dict = Depends(auth.current_actor)
):
    return await dialectic_text_save(_resolve_session_base(session_id, actor), req, actor)


@app.post("/api/sessions/{session_id}/text/events")
async def session_text_events_route(
    session_id: int, req: EditorEventsRequest, actor: dict = Depends(auth.current_actor)
):
    return await dialectic_text_events(_resolve_session_base(session_id, actor), req, actor)


@app.post("/api/sessions/{session_id}/positum")
async def session_positum_route(session_id: int, actor: dict = Depends(auth.current_actor)):
    return await dialectic_positum(_resolve_session_base(session_id, actor), actor)


@app.post("/api/sessions/{session_id}/tensions/{tid}")
def session_tension_route(
    session_id: int, tid: int, req: TensionAction, actor: dict = Depends(auth.current_actor)
):
    return resolve_tension(_resolve_session_base(session_id, actor), tid, req, actor)


@app.post("/api/sessions/{session_id}/retract")
def session_retract_route(
    session_id: int, req: RetractRequest, actor: dict = Depends(auth.current_actor)
):
    return retract(_resolve_session_base(session_id, actor), req, actor)


@app.post("/api/sessions/{session_id}/derive")
def session_derive_route(
    session_id: int, req: DeriveRequest, actor: dict = Depends(auth.current_actor)
):
    return derive(_resolve_session_base(session_id, actor), req, actor)


@app.get("/api/sessions/{session_id}/report")
def session_report_route(session_id: int, actor: dict = Depends(auth.current_actor)):
    return report(_resolve_session_base(session_id, actor), actor)


@app.get("/api/sessions/{session_id}/report.pdf")
def session_report_pdf_route(session_id: int, actor: dict = Depends(auth.current_actor)):
    return download_report_pdf(_resolve_session_base(session_id, actor), actor)


@app.get("/api/sessions/{session_id}/records")
def session_records_route(session_id: int, actor: dict = Depends(auth.current_actor)):
    return download_records(_resolve_session_base(session_id, actor), actor)


@app.get("/api/sessions/{session_id}/access")
def session_access_notes_route(session_id: int, actor: dict = Depends(auth.current_actor)):
    return owner_access_notes(_resolve_session_base(session_id, actor), actor)


@app.delete("/api/sessions/{session_id}")
def session_delete_route(session_id: int, actor: dict = Depends(auth.current_actor)):
    base = _resolve_session_base(session_id, actor)
    _authorize_base_access(base, actor)
    _refuse_study_record_deletion(base)
    reg = get_registry()
    with reg.platform_lock:
        pdb.close_session(reg.platform_con(), session_id)
    return delete_dialectic(base, actor)


# ── Health check ──


@app.get("/healthz")
def healthz(response: Response):
    """Unauthenticated liveness + readiness probe for external
    monitoring (uptime checks, load-balancer health, systemd
    watchdog). Returns 200 with `{status: "ok", ...}` when the
    platform DB is reachable and migrated; 503 with
    `{status: "degraded", ...}` otherwise.

    Deliberately cheap: a single `SELECT 1`-class read against the
    already-open platform connection. No per-base files are touched
    (a corrupt base must not flap the health check), and no auth is
    required (monitors don't carry credentials)."""
    checks: dict[str, str] = {}
    healthy = True

    # Platform DB reachable + schema version readable.
    try:
        con = get_registry().platform_con()
        row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        schema_version = int(row[0]) if row and row[0] else 0
        checks["platform_db"] = "ok"
    except Exception as e:
        logger.warning("Health check: platform DB probe failed: %s", e)
        checks["platform_db"] = f"error: {e}"
        schema_version = None
        healthy = False

    # Data directory writable (backups, exports, new bases all need it).
    try:
        if os.access(DATA_DIR, os.W_OK):
            checks["data_dir"] = "ok"
        else:
            checks["data_dir"] = "not writable"
            healthy = False
    except Exception as e:
        checks["data_dir"] = f"error: {e}"
        healthy = False

    body = {
        "status": "ok" if healthy else "degraded",
        # The *running* code's version. After a deploy, this is how to
        # tell the service really restarted onto the new release (a pip
        # upgrade alone leaves the old process serving the old code).
        "version": elenchus_version,
        "schema_version": schema_version,
        "phase_b_enabled": opponent.enable_phase_b,
        "llm_configured": opponent._has_api_key,
        # Whether the server can actually send mail. The sign-in page
        # uses it to say so, instead of promising a reset link or a
        # login link that will never arrive.
        "email_enabled": email_service_mod.active_backend() == "smtp",
        "checks": checks,
    }
    if not healthy:
        response.status_code = 503
    return body


# ── Static files ──

static_dir = os.path.join(os.path.dirname(__file__), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/sw.js")
def service_worker():
    """Serve the service worker with no-cache headers.

    Browsers cache `sw.js` in the regular HTTP cache; if it's served
    with default heuristic caching, a deployed SW change can take up
    to 24 hours to propagate. `Cache-Control: no-cache` makes the
    browser revalidate every load, so a new SW takes effect on the
    next page visit. The SW itself uses its `CACHE_NAME` versioning
    to invalidate cached *assets* — that part has always worked; this
    just ensures the SW file *replacing* the old SW is fetched
    promptly."""
    sw_path = os.path.join(static_dir, "sw.js")
    return FileResponse(
        sw_path,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/")
def index():
    """Serve index.html with no-cache headers for the same reason as
    sw.js: shell HTML caching delays auth / layout changes."""
    index_path = os.path.join(static_dir, "index.html")
    if os.path.exists(index_path):
        return FileResponse(
            index_path,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )
    return HTMLResponse("<h1>Elenchus</h1><p>Place index.html in ./static/</p>")


# ── Entry point ──


def _add_serve_args(parser) -> None:
    parser.add_argument("--port", "-p", type=int, default=None, help="Server port (default: 8741)")
    parser.add_argument(
        "--host",
        default=None,
        help=(
            "Address to listen on (default: every network interface; behind a reverse "
            "proxy use 127.0.0.1 so that only the proxy reaches the application)"
        ),
    )
    parser.add_argument("--api-key", default=None, help="LLM API key")
    parser.add_argument(
        "--base-url", default=None, help="LLM API base URL (e.g. https://openrouter.ai/api/v1)"
    )
    parser.add_argument("--model", default=None, help="LLM model name")
    parser.add_argument(
        "--protocol",
        default=None,
        choices=["anthropic", "openai"],
        help="API protocol (auto-detected from --base-url)",
    )
    parser.add_argument("--data-dir", default=None, help="Directory for .duckdb files")


LOG_LEVEL_ENV = "ELENCHUS_LOG_LEVEL"

# Where the server listens. The default — every network interface — is
# what `elenchus` has always done, and is what a laptop on a LAN or a
# container needs. Behind a reverse proxy on the same machine it leaves
# the plain-HTTP port reachable by anything that can reach the machine,
# around the proxy and its TLS; there, `ELENCHUS_HOST=127.0.0.1` (or
# `--host`) makes the proxy the only way in.
LISTEN_HOST_ENV = "ELENCHUS_HOST"
DEFAULT_LISTEN_HOST = "0.0.0.0"
_EVERY_INTERFACE = ("0.0.0.0", "::")

# Set by `elenchus serve` for the System tab; None under a bare
# `uvicorn elenchus.server:app`, whose own flags decide.
_LISTENING: dict | None = None


def _listen_host(flag: str | None = None) -> str:
    """The address to listen on: `--host`, else `ELENCHUS_HOST`, else
    every interface."""
    return (
        (flag or "").strip() or os.environ.get(LISTEN_HOST_ENV, "").strip() or DEFAULT_LISTEN_HOST
    )


def _configure_logging(command: str | None) -> None:
    """Give the app's own loggers somewhere to go.

    uvicorn configures only its own loggers. Without this the root
    logger has no handler, so every `logger.info` in `elenchus.*` — the
    ledger's old → new audit trail, each LLM call's tokens and latency,
    every alert, the base cache's closes, the startup schema version —
    was dropped before it reached the journal; only WARNING and above
    escaped, through Python's last-resort handler. The server logs at
    INFO by default; the one-off subcommands (`costs`, `audit`, …) at
    WARNING so their reports stay clean. `ELENCHUS_LOG_LEVEL` overrides
    either. A no-op if something (a test harness) already configured
    the root logger.
    """
    default = "INFO" if command in (None, "serve") else "WARNING"
    raw = os.environ.get(LOG_LEVEL_ENV, "").strip() or default
    level = logging.getLevelNamesMapping().get(raw.upper())
    if level is None:
        level = logging.getLevelNamesMapping()[default]
    logging.basicConfig(
        level=level, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr
    )
    if logging.getLevelNamesMapping().get(raw.upper()) is None:
        logger.warning("%s=%r is not a log level; using %s", LOG_LEVEL_ENV, raw, default)


def _run_serve(args) -> None:
    import uvicorn

    # CLI args override env vars
    global DATA_DIR
    if args.data_dir:
        DATA_DIR = args.data_dir
        os.makedirs(DATA_DIR, exist_ok=True)
        # The registry was built at import time on the env-derived
        # directory; without this the server would run on that one
        # while logging this one (and migrate the wrong platform DB).
        init_registry(DATA_DIR)

    opponent.reconfigure(
        model=args.model,
        api_key=args.api_key,
        base_url=args.base_url,
        protocol=args.protocol,
    )

    global _LISTENING
    port = args.port or int(os.environ.get("PORT", 8741))
    host = _listen_host(getattr(args, "host", None))
    every_interface = host in _EVERY_INTERFACE
    _LISTENING = {"host": host, "port": port, "every_interface": every_interface}
    logger.info("Elenchus server starting on http://localhost:%d", port)
    if every_interface:
        logger.info(
            "Listening on every network interface (%s), port %d. Behind a reverse proxy, "
            "set %s=127.0.0.1 so that only the proxy reaches the application.",
            host,
            port,
            LISTEN_HOST_ENV,
        )
    else:
        logger.info("Listening on %s only, port %d", host, port)
    logger.info("Data directory: %s", os.path.abspath(DATA_DIR))
    uvicorn.run(app, host=host, port=port)


def _run_admin_create(args) -> None:
    """Create (or update) an admin actor. Idempotent: if an actor with
    the given email already exists, optionally updates their password
    (with confirmation)."""
    import getpass

    from . import auth
    from .db import get_registry
    from .db import platform as pdb

    # The platform DB needs to be migrated before any actor can be
    # created. The registry was initialized at module import; we just
    # need to apply migrations explicitly here (lifespan-startup
    # migration only runs when serving).
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()

    existing = pdb.find_actor_by_email(con, args.email)

    password = args.password or os.environ.get("ELENCHUS_ADMIN_PASSWORD")
    if password is None:
        if existing:
            prompt = f"Actor {args.email!r} exists. New password (or empty to skip): "
        else:
            prompt = f"Password for admin {args.email!r}: "
        password = getpass.getpass(prompt)
        if password and not existing:
            confirm = getpass.getpass("Confirm password: ")
            if password != confirm:
                print("Passwords do not match. Aborting.")
                return

    if existing:
        if not password:
            print(f"No change. Existing actor: id={existing['id']}, kind={existing['kind']}")
            return
        with reg.platform_lock:
            pdb.update_actor_password(con, existing["id"], auth.hash_password(password))
        print(f"Updated password for actor id={existing['id']} ({args.email})")
        return

    with reg.platform_lock:
        actor_id = pdb.create_actor(
            con,
            kind="admin",
            email=args.email,
            display_name=args.name,
            password_hash=auth.hash_password(password) if password else None,
        )
    print(f"Created admin actor id={actor_id} ({args.email})")


def _run_audit(args) -> None:
    """Walk the data directory and platform DB, print drift report."""
    from . import audit as audit_mod_local

    reg = get_registry()
    reg.migrate_platform()  # make sure tables exist before we query them
    report = audit_mod_local.audit_platform(DATA_DIR)
    print(audit_mod_local.format_report(report))


def _run_costs(args) -> None:
    """Print the cost report (`costs.build_report`) — the same figures
    as the admin dashboard, for a grant report or a post-run record."""
    import json

    reg = get_registry()
    reg.migrate_platform()
    report = costs_mod.build_report(reg.platform_con(), days=args.days)
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(costs_mod.format_report(report))


def _run_migrate_legacy(args) -> None:
    """Migrate every legacy flat-layout dialectic into the multi-user
    platform layout. Idempotent; safe to re-run."""
    from .legacy import DEFAULT_ADMIN_EMAIL, migrate_legacy

    summary = migrate_legacy(
        DATA_DIR,
        admin_email=args.admin_email or DEFAULT_ADMIN_EMAIL,
        create_admin=args.create_admin,
        admin_password=args.admin_password,
    )

    print(f"Legacy migration complete (admin id={summary['admin_id']}, {summary['admin_email']}):")
    if not summary["migrated"]:
        print("  (no legacy files found)")
    for item in summary["migrated"]:
        print(f"  {item['action']:<18} {item['name']} → {item['path']}")
    if summary["errors"]:
        print(f"\nErrors ({len(summary['errors'])}):")
        for err in summary["errors"]:
            print(f"  {err['path']}: {err['error']}")


def _run_sim(args) -> None:
    """Run the agent-driven pilot simulation and print the report.
    Exits non-zero if any problems were found, so CI fails on a broken
    flow."""
    import sys

    from .sim import run_simulation
    from .sim.report import render_text

    report = run_simulation(
        driver_mode=args.driver,
        participants=args.participants,
        judges=args.judges,
        study_id=args.study_id,
    )
    print(render_text(report, show_timeline=not args.quiet))
    sys.exit(0 if report.ok else 1)


def main():
    import argparse

    parser = argparse.ArgumentParser(
        description="Elenchus — dialectical knowledge base construction"
    )
    subparsers = parser.add_subparsers(dest="command")

    # `serve` subcommand — same as the default no-subcommand behavior.
    serve = subparsers.add_parser("serve", help="Start the web server (default)")
    _add_serve_args(serve)

    # `admin` subcommand group
    admin = subparsers.add_parser("admin", help="Administrative commands")
    admin_subs = admin.add_subparsers(dest="admin_action")
    create = admin_subs.add_parser("create", help="Create (or update) an admin actor")
    create.add_argument("--email", required=True, help="Admin email address")
    create.add_argument("--name", required=True, help="Admin display name")
    create.add_argument(
        "--password",
        default=None,
        help="Password (prompts interactively if omitted; also reads ELENCHUS_ADMIN_PASSWORD)",
    )

    # `audit` subcommand — report drift between platform DB and disk.
    subparsers.add_parser(
        "audit",
        help="Audit platform DB vs filesystem and per-base actor references",
    )

    # `costs` subcommand — the cost dashboard's report, for the record.
    costs_p = subparsers.add_parser(
        "costs",
        help="Print LLM spend priced from recorded tokens (stop the server first: "
        "DuckDB allows one process per file)",
    )
    costs_p.add_argument(
        "--days", type=int, default=30, help="Window for the breakdowns; 0 = all time"
    )
    costs_p.add_argument("--json", action="store_true", help="Emit the full report as JSON")

    # `migrate-legacy` subcommand — relocate legacy single-user dialectics
    # into the multi-user platform layout.
    mig = subparsers.add_parser(
        "migrate-legacy",
        help="Migrate flat-layout dialectics into bases/{actor_id}/{name}.duckdb",
    )
    mig.add_argument(
        "--admin-email",
        default=None,
        help="Email of the admin actor that will own the migrated bases (default: admin@local)",
    )
    mig.add_argument(
        "--create-admin",
        action="store_true",
        help="Create the admin actor if it doesn't exist (default: error out)",
    )
    mig.add_argument(
        "--admin-password",
        default=None,
        help="Initial password for the admin if --create-admin is used (optional)",
    )

    # `sim` subcommand — agent-driven pilot simulation.
    sim = subparsers.add_parser(
        "sim",
        help="Run an agent-driven pilot-study simulation (platform robustness check)",
    )
    sim.add_argument(
        "--driver",
        choices=["scripted", "llm"],
        default="scripted",
        help="Persona engine: 'scripted' (free, deterministic, CI) or "
        "'llm' (real LLM personas; needs an API key)",
    )
    sim.add_argument("--participants", type=int, default=4, help="Number of participants")
    sim.add_argument("--judges", type=int, default=2, help="Number of judges")
    sim.add_argument("--study-id", default="SIM", help="Study identifier")
    sim.add_argument("--quiet", action="store_true", help="Suppress the step-by-step timeline")

    # `restore` subcommand — rebuild a data directory from a backup.
    rst = subparsers.add_parser(
        "restore",
        help="Rebuild a data directory from a backup archive, or check that one can be "
        "restored (offline: never touches a running server's files)",
    )
    rst.add_argument("archive", help="The backup: elenchus-….tar.gz or ….tar.gz.enc")
    rst.add_argument(
        "--into", default=None, help="Directory to restore into: must not exist, or be empty"
    )
    rst.add_argument(
        "--verify-only",
        action="store_true",
        help="Decrypt and load everything in memory; write nothing",
    )
    rst.add_argument(
        "--key-file",
        default=None,
        help="File whose first line is the backup key (default: ELENCHUS_BACKUP_KEY)",
    )
    rst.add_argument("--json", action="store_true", help="Print the report as JSON")

    # Default to `serve` when invoked without a subcommand. Re-parse
    # under the serve subparser so its args are available.
    if len(sys.argv) == 1 or (sys.argv[1].startswith("-") and sys.argv[1] != "-h"):
        # No subcommand given, or first arg is a flag (e.g. --port) →
        # treat as serve.
        sys.argv.insert(1, "serve")

    args = parser.parse_args()
    _configure_logging(args.command)

    if args.command in (None, "serve"):
        _run_serve(args)
    elif args.command == "admin":
        if args.admin_action == "create":
            _run_admin_create(args)
        else:
            admin.print_help()
    elif args.command == "audit":
        _run_audit(args)
    elif args.command == "costs":
        _run_costs(args)
    elif args.command == "migrate-legacy":
        _run_migrate_legacy(args)
    elif args.command == "sim":
        _run_sim(args)
    elif args.command == "restore":
        from . import restore as restore_mod

        code = restore_mod.run_cli(args)
        # Loading this module made the default data directory; a restore
        # uses none. `rmdir` only ever removes an empty directory, so on
        # a fresh machine no stray `./dialectics` is left behind and a
        # real data directory is never touched.
        with contextlib.suppress(OSError):
            os.rmdir(DATA_DIR)
        sys.exit(code)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
