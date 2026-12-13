"""
llm_client.py — single chokepoint for every LLM API call.

The previous architecture had Opponent._chat / _async_chat dispatch
directly to the Anthropic or OpenAI SDK. That worked for the
single-user path but provided no single place to:

  * classify failures into actionable categories
  * retry the retryable ones with exponential backoff
  * record token usage and latency for cost tracking
  * emit structured events the alerting subsystem can subscribe to

This module is the chokepoint that does all of that. Opponent still
owns the prompt + state-to-messages translation + speech-act dispatch;
the network-IO portion is delegated here.

Two entry points: `LLMClient.chat()` (sync, for CLI) and
`LLMClient.achat()` (async, for the FastAPI route). Both return a
`ChatResult` carrying the response text plus all the metadata
downstream subsystems need (category, attempts, latency, token
counts, captured exception). Callers decide what to do with a
non-success result; the client itself only handles the retry policy.

The classification is exhaustive over the documented exception
hierarchies in `anthropic` (>= 0.40) and `openai` (>= 1.0). Unknown
exceptions fall into `UNKNOWN`. That category is non-retryable so a
genuinely novel failure surfaces immediately instead of silently
burning retries.

**One layer of retries, and this is it.** The provider clients are
built with `max_retries=0` (`Opponent._client_kwargs`). Left to their
defaults the libraries retry twice inside each attempt made here — one
failing call was nine requests with three recorded — and wait as long
as the provider's `Retry-After` header says, the Anthropic library
without any limit: a reply asking for 20 seconds kept the caller 123
seconds (six waits), past the reverse proxy's patience. Here the
attempts are counted, what the provider asks is honoured only while it
fits `max_total_wait_s`, and a `ChatResult` says what happened:
`attempts` is the number of requests made, `waited_ms` the time spent
between them, `retry_after_s` what the provider last asked for.

**And a call has an end.** One request to the provider is given
`request_timeout_s` (60 s; the libraries' own limit is ten minutes), and
the whole call — every request and every wait — `max_call_s` (90 s):
each request gets what is left of the call or its own limit, whichever
is less, and no further request is begun with less than
`MIN_ATTEMPT_S` left. The numbers come from what this model has taken
in use (the longest of 102 calls: 21 s; the longest reply the
application asks for, at the slowest speed seen: 55 s) and from the
reverse proxy, which stops waiting at 120 s while the request runs on —
the application must have answered first. Both are settings
(`ELENCHUS_LLM_REQUEST_SECONDS`, `ELENCHUS_LLM_CALL_SECONDS`), because
the proxy's patience is the deployment's.

On the async path the limit on a request is a wall-clock one
(`asyncio.wait_for` behind the library's own timeout). On the sync path
it is the library's: the provider may not be silent for that long, which
for a reply that arrives whole is the same thing.
"""

from __future__ import annotations

import asyncio
import email.utils
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

logger = logging.getLogger(__name__)


# ── How long a call may take ─────────────────────────────────────────

REQUEST_SECONDS = 60.0  # one request to the provider
CALL_SECONDS = 90.0  # a whole call: every request and every wait between them
REQUEST_SECONDS_ENV = "ELENCHUS_LLM_REQUEST_SECONDS"
CALL_SECONDS_ENV = "ELENCHUS_LLM_CALL_SECONDS"
# A request is not begun with less than this left of the call.
MIN_ATTEMPT_S = 5.0
# How far behind the library's own timeout the async wall clock stands.
_ASYNC_GRACE_S = 1.0


def configured_limits(environ=None) -> dict:
    """The two limits as configured: `request_seconds`, `call_seconds`,
    and `problems` — a sentence for each variable that is set to
    something that is not a positive number (it is not used; the default
    is). A request limit above the call's is no problem: the call's is
    the one that bites."""
    import os

    env = os.environ if environ is None else environ
    out: dict = {"problems": []}
    for key, name, default in (
        ("request_seconds", REQUEST_SECONDS_ENV, REQUEST_SECONDS),
        ("call_seconds", CALL_SECONDS_ENV, CALL_SECONDS),
    ):
        raw = (env.get(name) or "").strip()
        value = default
        if raw:
            try:
                value = float(raw)
            except ValueError:
                value = float("nan")
            if not math.isfinite(value) or value <= 0:
                out["problems"].append(
                    f"{name} is set to {raw!r}, which is not a number of seconds above zero: "
                    f"it is not used, and the limit stays {default:.0f} seconds."
                )
                value = default
        out[key] = value
    return out


# ── Result shape ─────────────────────────────────────────────────────


class ChatCategory(StrEnum):
    """Classified outcome of one LLM call (final attempt after any retries).

    `SUCCESS` is the only category that carries a usable `text`. All
    others mean the call failed; the caller chooses whether to surface
    that as an error to the user or to fall back to some other path.
    """

    SUCCESS = "success"
    RATE_LIMIT = "rate_limit"  # 429 — provider says back off
    PROVIDER_ERROR = "provider_error"  # 5xx — provider is having a bad day
    AUTH_FAILURE = "auth_failure"  # 401/403 — key invalid / revoked / missing perms
    TIMEOUT = "timeout"  # request hit our or the SDK's timeout
    CONTENT_POLICY = "content_policy"  # provider refused on safety grounds
    TOKEN_OVERFLOW = "token_overflow"  # context window exceeded or max_tokens too high
    NETWORK_ERROR = "network_error"  # DNS / connection / TLS failure before HTTP
    BAD_REQUEST = "bad_request"  # 4xx that isn't auth/policy/tokens — programming error
    UNKNOWN = "unknown"  # caught Exception we couldn't classify


# Categories where retrying again with the same payload may succeed.
# Auth / content-policy / token-overflow are deterministic failures of
# the request itself — retrying changes nothing.
RETRYABLE = frozenset(
    {
        ChatCategory.RATE_LIMIT,
        ChatCategory.PROVIDER_ERROR,
        ChatCategory.TIMEOUT,
        ChatCategory.NETWORK_ERROR,
    }
)


# Sampling temperature. The Anthropic API takes none: on API version
# 2026-10-21 a request that carries `temperature`, `top_p` or `top_k` is
# refused on every model, even at the default value, and the library
# (2.0 and later) has no such argument. The provider's own default
# applies — 1.0, which is also what this application sent explicitly
# while it could, so nothing about the output changed when it stopped.
# An OpenAI-compatible provider still takes one; it is sent only when an
# operator configured it (`ELENCHUS_TEMPERATURE`).
#
# A `ChatResult.temperature` is what was *sent*: None means not sent,
# the provider's default.
PROVIDER_DEFAULT_TEMPERATURE = 1.0  # what "not sent" amounts to; never sent itself


def sendable_temperature(protocol: str, configured: float | None) -> float | None:
    """The temperature a request on `protocol` carries: the configured
    one for an OpenAI-compatible provider, none at all for Anthropic."""
    return configured if protocol == "openai" else None


@dataclass
class ChatResult:
    """Outcome of a single (possibly-retried) LLM chat call."""

    category: ChatCategory
    text: str = ""
    attempts: int = 0
    latency_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = ""
    error_message: str | None = None
    exception_type: str | None = None
    # The call's identity, for the study's model-stability protocol: the
    # model the provider *says* answered (it may carry a release date the
    # requested name doesn't), the provider's request id, and the
    # sampling parameters that were sent. Empty / None when unknown.
    response_model: str = ""
    request_id: str = ""
    temperature: float | None = None
    max_tokens: int | None = None
    # The retries: time spent waiting between attempts, and what the
    # provider last asked the caller to wait (`Retry-After`), if it did.
    # `attempts` above is the number of requests actually made.
    waited_ms: int = 0
    retry_after_s: float | None = None
    # Whether the request carried an answer format (structured outputs,
    # `answer_format.py`), and why the provider says the reply ended
    # (Anthropic `stop_reason`, OpenAI `finish_reason`; empty if unknown).
    # A reply that hit the token limit may be cut short of its format.
    constrained: bool = False
    stop_reason: str = ""
    # Free-form metadata that subscribers may attach (e.g. trace id).
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.category == ChatCategory.SUCCESS

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


# ── Exception classification ─────────────────────────────────────────


def classify_exception(exc: BaseException) -> ChatCategory:
    """Map a provider-SDK exception to a `ChatCategory`.

    Handles both `anthropic` and `openai` exception hierarchies. The
    classification is structural (isinstance on the exception class)
    plus message-substring matching for the cases where the SDK
    overloads a single exception class to mean several things —
    notably `BadRequestError`, which covers token-overflow,
    content-policy, and pure-malformed-payload failures.
    """
    # Anthropic
    try:
        import anthropic

        if isinstance(exc, anthropic.AuthenticationError):
            return ChatCategory.AUTH_FAILURE
        if isinstance(exc, anthropic.PermissionDeniedError):
            return ChatCategory.AUTH_FAILURE
        if isinstance(exc, anthropic.RateLimitError):
            return ChatCategory.RATE_LIMIT
        if isinstance(exc, anthropic.APITimeoutError):
            return ChatCategory.TIMEOUT
        if isinstance(exc, anthropic.APIConnectionError):
            return ChatCategory.NETWORK_ERROR
        if isinstance(exc, anthropic.InternalServerError):
            return ChatCategory.PROVIDER_ERROR
        if isinstance(exc, anthropic.BadRequestError):
            return _classify_bad_request_message(str(exc))
        if isinstance(exc, anthropic.NotFoundError):
            return ChatCategory.BAD_REQUEST  # model name typo, missing resource
        if isinstance(exc, anthropic.APIStatusError):
            return _classify_status_code(getattr(exc, "status_code", 0), str(exc))
        if isinstance(exc, anthropic.APIError):
            # APIError is the root; fall through to UNKNOWN if no subclass matched.
            pass
    except ImportError:
        pass

    # OpenAI (analogous hierarchy)
    try:
        import openai

        if isinstance(exc, openai.AuthenticationError):
            return ChatCategory.AUTH_FAILURE
        if isinstance(exc, openai.PermissionDeniedError):
            return ChatCategory.AUTH_FAILURE
        if isinstance(exc, openai.RateLimitError):
            return ChatCategory.RATE_LIMIT
        if isinstance(exc, openai.APITimeoutError):
            return ChatCategory.TIMEOUT
        if isinstance(exc, openai.APIConnectionError):
            return ChatCategory.NETWORK_ERROR
        if isinstance(exc, openai.InternalServerError):
            return ChatCategory.PROVIDER_ERROR
        if isinstance(exc, openai.BadRequestError):
            return _classify_bad_request_message(str(exc))
        if isinstance(exc, openai.NotFoundError):
            return ChatCategory.BAD_REQUEST
        if isinstance(exc, openai.APIStatusError):
            return _classify_status_code(getattr(exc, "status_code", 0), str(exc))
    except ImportError:
        pass

    # Fall back to asyncio's own timeout if neither SDK matched.
    if isinstance(exc, asyncio.TimeoutError | TimeoutError):
        return ChatCategory.TIMEOUT

    return ChatCategory.UNKNOWN


def _classify_bad_request_message(msg: str) -> ChatCategory:
    """`BadRequestError` is overloaded by both SDKs — pick a finer
    category by looking at the message text. Falls back to BAD_REQUEST
    for genuine 4xx-the-request-is-malformed cases."""
    m = msg.lower()
    if "content_policy" in m or "content policy" in m or "safety" in m or "refused" in m:
        return ChatCategory.CONTENT_POLICY
    if (
        "context length" in m
        or "context_length" in m
        or "maximum context" in m
        or "max_tokens" in m
        or "too many tokens" in m
        or "token limit" in m
    ):
        return ChatCategory.TOKEN_OVERFLOW
    return ChatCategory.BAD_REQUEST


def _classify_status_code(status: int, msg: str) -> ChatCategory:
    """Map a raw HTTP status to a category when we only have a generic
    `APIStatusError`. Used as the fallback when the SDK hasn't raised
    one of the more specific subclasses."""
    if status == 429:
        return ChatCategory.RATE_LIMIT
    if status in (401, 403):
        return ChatCategory.AUTH_FAILURE
    if status == 408:
        return ChatCategory.TIMEOUT
    if 500 <= status < 600:
        return ChatCategory.PROVIDER_ERROR
    if status == 400:
        return _classify_bad_request_message(msg)
    if 400 <= status < 500:
        return ChatCategory.BAD_REQUEST
    return ChatCategory.UNKNOWN


# ── What the provider asked for ──────────────────────────────────────


def _reply_header(exc: BaseException, name: str) -> str | None:
    """A header of the HTTP reply that came with `exc`, if there was one."""
    headers = getattr(getattr(exc, "response", None), "headers", None)
    if headers is None:
        return None
    try:
        value = headers.get(name)
    except Exception:  # noqa: BLE001 — a stand-in that is not a mapping
        return None
    return value if isinstance(value, str) else None


def provider_retry_after(exc: BaseException) -> float | None:
    """Seconds the provider asked the caller to wait before another
    request: `retry-after-ms` (milliseconds, which both providers send),
    else `Retry-After` — a number of seconds or an HTTP date. None when
    there was no reply, no such header, or nothing usable in it (not a
    number, not finite, not in the future)."""
    seconds: float | None = None
    in_ms = _reply_header(exc, "retry-after-ms")
    if in_ms is not None:
        try:
            seconds = float(in_ms) / 1000
        except ValueError:
            seconds = None
    if seconds is None:
        raw = _reply_header(exc, "retry-after")
        if raw is None:
            return None
        try:
            seconds = float(raw)
        except ValueError:
            try:
                when = email.utils.parsedate_to_datetime(raw)
            except (TypeError, ValueError, IndexError):
                return None
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            seconds = (when - datetime.now(UTC)).total_seconds()
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return seconds


def provider_forbids_retry(exc: BaseException) -> bool:
    """`x-should-retry: false` on the reply — the provider's own word
    that the same request again will not help."""
    return (_reply_header(exc, "x-should-retry") or "").strip().lower() == "false"


# ── The client ───────────────────────────────────────────────────────


@dataclass
class _ProviderAdapter:
    """Per-protocol wiring: how to format the request and where to
    pull the response text + usage out of."""

    protocol: str

    def build_kwargs(
        self,
        *,
        model: str,
        messages: list[dict],
        system: str | None,
        max_tokens: int,
        temperature: float | None = None,
        output_schema: dict | None = None,
    ) -> dict:
        """The request's arguments. `output_schema`, when given, is the
        JSON schema the answer must follow (structured outputs): sent as
        `output_config.format` on the Anthropic protocol, and not at all on
        an OpenAI-compatible one, whose support varies by provider — the
        caller learns which from `ChatResult.constrained`."""
        if self.protocol == "openai":
            oai_messages = []
            if system:
                oai_messages.append({"role": "system", "content": system})
            oai_messages.extend(messages)
            kwargs = {
                "model": model,
                "max_tokens": max_tokens,
                "messages": oai_messages,
            }
        else:  # Anthropic
            kwargs = {"model": model, "max_tokens": max_tokens, "messages": messages}
            if system:
                kwargs["system"] = system
            if output_schema is not None:
                kwargs["output_config"] = {
                    "format": {"type": "json_schema", "schema": output_schema}
                }
        # Anthropic: no sampling parameter, whatever the caller passed.
        temperature = sendable_temperature(self.protocol, temperature)
        if temperature is not None:
            kwargs["temperature"] = temperature
        return kwargs

    @staticmethod
    def extract_identity(response) -> tuple[str, str]:
        """(model the provider reports, request id) — both SDKs expose
        them as `response.model` / `response.id`. Empty when absent or
        not a string (a stub, an unusual response)."""
        model = getattr(response, "model", None)
        rid = getattr(response, "id", None)
        return (
            model if isinstance(model, str) else "",
            rid if isinstance(rid, str) else "",
        )

    def extract_stop_reason(self, response) -> str:
        """Why the reply ended, as the provider says: `end_turn`,
        `max_tokens`, `refusal`… (Anthropic) or `stop`, `length`…
        (OpenAI). Empty when absent."""
        if self.protocol == "openai":
            choices = getattr(response, "choices", None) or []
            reason = getattr(choices[0], "finish_reason", None) if choices else None
        else:
            reason = getattr(response, "stop_reason", None)
        return reason if isinstance(reason, str) else ""

    def extract_text(self, response) -> str:
        if self.protocol == "openai":
            return response.choices[0].message.content or ""
        return response.content[0].text

    def extract_usage(self, response) -> tuple[int, int]:
        """Return (prompt_tokens, completion_tokens). Best-effort: both
        SDKs expose this as `response.usage` but the field names differ
        and either may be absent on streaming / unusual responses."""
        usage = getattr(response, "usage", None)
        if usage is None:
            return (0, 0)
        if self.protocol == "openai":
            return (
                int(getattr(usage, "prompt_tokens", 0) or 0),
                int(getattr(usage, "completion_tokens", 0) or 0),
            )
        # Anthropic — input_tokens / output_tokens
        return (
            int(getattr(usage, "input_tokens", 0) or 0),
            int(getattr(usage, "output_tokens", 0) or 0),
        )


class LLMClient:
    """Wraps a provider SDK with classification, retry, and metrics.

    `sync_client` / `async_client` are the already-built SDK clients
    (anthropic.Anthropic / anthropic.AsyncAnthropic, or the OpenAI
    equivalents), built to make no retries of their own. The LLMClient
    itself is protocol-aware via the `protocol` argument, which
    switches the request-shape adapter.

    The retry policy, all of it:

    * A failure in a retryable category is tried again, up to
      `max_attempts` requests in all (4).
    * Before each further request it waits `base_backoff_s * 2**n` —
      1 s, 2 s, 4 s — or what the provider asked for (`Retry-After`),
      whichever is longer.
    * The waits of one call add up to at most `max_total_wait_s` (30 s).
      A wait that would not fit is not begun: the call ends there, and
      the result says how long the provider asked for. So does a reply
      that carries `x-should-retry: false`.

    * One request is given `request_timeout_s` (60 s) or what is left
      of the call, whichever is less; the whole call `max_call_s` (90 s),
      and no request is begun with less than `MIN_ATTEMPT_S` of it left.

    With no `Retry-After` that is 7 s of waiting; never more than 30 s;
    and the caller hears within `max_call_s` whatever the provider does.
    """

    def __init__(
        self,
        *,
        protocol: str,
        model: str,
        sync_client=None,
        async_client=None,
        max_attempts: int = 4,
        base_backoff_s: float = 1.0,
        max_backoff_s: float = 8.0,
        max_total_wait_s: float = 30.0,
        request_timeout_s: float = REQUEST_SECONDS,
        max_call_s: float = CALL_SECONDS,
        temperature: float | None = None,
    ):
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if base_backoff_s < 0:
            raise ValueError("base_backoff_s must be >= 0")
        if max_total_wait_s < 0:
            raise ValueError("max_total_wait_s must be >= 0")
        if request_timeout_s <= 0 or max_call_s <= 0:
            raise ValueError("request_timeout_s and max_call_s must be > 0")
        self.protocol = protocol
        self.model = model
        self.sync_client = sync_client
        self.async_client = async_client
        self.max_attempts = max_attempts
        self.base_backoff_s = base_backoff_s
        self.max_backoff_s = max_backoff_s
        self.max_total_wait_s = max_total_wait_s
        self.request_timeout_s = request_timeout_s
        self.max_call_s = max_call_s
        self.min_attempt_s = MIN_ATTEMPT_S
        # What a request will carry — and so what each result records.
        self.temperature = sendable_temperature(protocol, temperature)
        self._adapter = _ProviderAdapter(protocol=protocol)

    # ── Sync entry point ─────────────────────────────────────────────

    def chat(
        self,
        messages: list[dict],
        *,
        system: str | None = None,
        max_tokens: int = 2000,
        model: str | None = None,
        output_schema: dict | None = None,
    ) -> ChatResult:
        """Synchronous chat call. Retries internally on retryable
        categories. Always returns a `ChatResult` — never raises."""
        if self.sync_client is None:
            return ChatResult(
                category=ChatCategory.BAD_REQUEST,
                model=model or self.model,
                error_message="LLMClient has no sync_client configured",
                exception_type="ConfigurationError",
            )

        use_model = model or self.model
        kwargs = self._adapter.build_kwargs(
            model=use_model,
            messages=messages,
            system=system,
            max_tokens=max_tokens,
            temperature=self.temperature,
            output_schema=output_schema,
        )
        call = _Call(
            model=use_model,
            max_tokens=max_tokens,
            limit_s=self.max_call_s,
            constrained="output_config" in kwargs,
        )

        for attempt in range(1, self.max_attempts + 1):
            call.attempts = attempt
            try:
                response = self._sync_send(kwargs, self._request_timeout(call))
                return self._succeeded(call, response)
            except Exception as exc:  # noqa: BLE001 — we classify it
                wait = self._after_failure(call, exc)
                if wait is None:
                    break
                time.sleep(wait)
                call.waited_s += wait

        return self._failed(call)

    # ── Async entry point ────────────────────────────────────────────

    async def achat(
        self,
        messages: list[dict],
        *,
        system: str | None = None,
        max_tokens: int = 2000,
        model: str | None = None,
        output_schema: dict | None = None,
    ) -> ChatResult:
        """Async chat call — same contract as `chat()`, but awaitable
        and uses `asyncio.sleep` for backoff so the event loop stays
        responsive during retry waits."""
        if self.async_client is None:
            return ChatResult(
                category=ChatCategory.BAD_REQUEST,
                model=model or self.model,
                error_message="LLMClient has no async_client configured",
                exception_type="ConfigurationError",
            )

        use_model = model or self.model
        kwargs = self._adapter.build_kwargs(
            model=use_model,
            messages=messages,
            system=system,
            max_tokens=max_tokens,
            temperature=self.temperature,
            output_schema=output_schema,
        )
        call = _Call(
            model=use_model,
            max_tokens=max_tokens,
            limit_s=self.max_call_s,
            constrained="output_config" in kwargs,
        )

        for attempt in range(1, self.max_attempts + 1):
            call.attempts = attempt
            try:
                response = await self._async_send(kwargs, self._request_timeout(call))
                return self._succeeded(call, response)
            except Exception as exc:  # noqa: BLE001 — we classify it
                wait = self._after_failure(call, exc)
                if wait is None:
                    break
                await asyncio.sleep(wait)
                call.waited_s += wait

        return self._failed(call)

    # ── Internals ────────────────────────────────────────────────────

    def _request_timeout(self, call: _Call) -> float:
        """What the next request is given: its own limit, or what is
        left of the call when that is less."""
        left = call.limit_s - (time.monotonic() - call.started)
        return max(0.001, min(self.request_timeout_s, left))

    def _sync_send(self, kwargs: dict, timeout: float):
        if self.protocol == "openai":
            return self.sync_client.chat.completions.create(**kwargs, timeout=timeout)
        return self.sync_client.messages.create(**kwargs, timeout=timeout)

    async def _async_send(self, kwargs: dict, timeout: float):
        """The library is given the limit, and the wall clock stands a
        second behind it: a reply that trickles in keeps a read timeout
        from ever firing, and this ends it all the same."""
        if self.protocol == "openai":
            sending = self.async_client.chat.completions.create(**kwargs, timeout=timeout)
        else:
            sending = self.async_client.messages.create(**kwargs, timeout=timeout)
        return await asyncio.wait_for(sending, timeout + _ASYNC_GRACE_S)

    def _backoff_for(self, attempt: int) -> float:
        """Exponential backoff capped at `max_backoff_s`. attempt is
        1-indexed so the first retry waits `base_backoff_s`, the
        second `2 * base_backoff_s`, etc."""
        return min(self.base_backoff_s * (2 ** (attempt - 1)), self.max_backoff_s)

    def _succeeded(self, call: _Call, response) -> ChatResult:
        text = self._adapter.extract_text(response)
        resp_model, req_id = self._adapter.extract_identity(response)
        p_tok, c_tok = self._adapter.extract_usage(response)
        stop_reason = self._adapter.extract_stop_reason(response)
        elapsed_ms = int((time.monotonic() - call.started) * 1000)
        logger.info(
            "LLM call ok: model=%s response_model=%s request_id=%s attempts=%d "
            "latency_ms=%d waited_ms=%d prompt_tokens=%d completion_tokens=%d "
            "stop_reason=%s constrained=%s",
            call.model,
            resp_model,
            req_id,
            call.attempts,
            elapsed_ms,
            int(call.waited_s * 1000),
            p_tok,
            c_tok,
            stop_reason or "-",
            call.constrained,
        )
        if stop_reason in ("max_tokens", "length", "refusal"):
            logger.warning(
                "LLM reply ended by %s (model=%s request_id=%s, %d output tokens): "
                "it may be cut short of its format",
                stop_reason,
                resp_model or call.model,
                req_id,
                c_tok,
            )
        return ChatResult(
            category=ChatCategory.SUCCESS,
            text=text,
            attempts=call.attempts,
            latency_ms=elapsed_ms,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            model=call.model,
            temperature=self.temperature,
            max_tokens=call.max_tokens,
            response_model=resp_model,
            request_id=req_id,
            waited_ms=int(call.waited_s * 1000),
            constrained=call.constrained,
            stop_reason=stop_reason,
        )

    def _after_failure(self, call: _Call, exc: BaseException) -> float | None:
        """Record a failed request on `call` and say how long to wait
        before the next one — or None when there is to be no next one.
        When that is for a reason other than the category or the number
        of requests, the reason is left on `call.stopped`."""
        call.last_error = exc
        call.category = classify_exception(exc)
        call.asked_s = provider_retry_after(exc)
        if call.category not in RETRYABLE:
            return None
        if call.attempts >= self.max_attempts:
            return None
        if provider_forbids_retry(exc):
            call.stopped = "not retried: the provider said another request would not help"
            return None
        wait = max(self._backoff_for(call.attempts), call.asked_s or 0.0)
        if call.waited_s + wait > self.max_total_wait_s:
            if call.asked_s is not None and call.asked_s >= wait:
                call.stopped = (
                    f"not retried: the provider asked to wait {call.asked_s:.0f} s, and a call "
                    f"waits at most {self.max_total_wait_s:.0f} s in all"
                )
            else:
                call.stopped = (
                    f"not retried: a call waits at most {self.max_total_wait_s:.0f} s in all"
                )
            return None
        used = time.monotonic() - call.started
        if call.limit_s - used - wait < self.min_attempt_s:
            call.stopped = (
                f"not retried: {used:.0f} s of the {call.limit_s:.0f} s a call may take were used"
            )
            return None
        logger.warning(
            "LLM call failed (%s); request %d of at most %d, next in %.1fs%s: %s",
            call.category.value,
            call.attempts,
            self.max_attempts,
            wait,
            f" (the provider asked for {call.asked_s:.1f}s)" if call.asked_s is not None else "",
            exc,
        )
        return wait

    def _failed(self, call: _Call) -> ChatResult:
        elapsed_ms = int((time.monotonic() - call.started) * 1000)
        logger.error(
            "LLM call failed: model=%s category=%s attempts=%d latency_ms=%d waited_ms=%d "
            "retry_after_s=%s%s error=%s",
            call.model,
            call.category.value,
            call.attempts,
            elapsed_ms,
            int(call.waited_s * 1000),
            f"{call.asked_s:.1f}" if call.asked_s is not None else "-",
            f" ({call.stopped})" if call.stopped else "",
            call.last_error,
        )
        message = str(call.last_error) if call.last_error else None
        if message is not None and call.stopped:
            message = f"{message} ({call.stopped})"
        return ChatResult(
            category=call.category,
            text="",
            attempts=call.attempts,
            latency_ms=elapsed_ms,
            model=call.model,
            temperature=self.temperature,
            max_tokens=call.max_tokens,
            error_message=message,
            exception_type=type(call.last_error).__name__ if call.last_error else None,
            waited_ms=int(call.waited_s * 1000),
            retry_after_s=call.asked_s,
            constrained=call.constrained,
        )


@dataclass
class _Call:
    """One call's progress through its attempts."""

    model: str
    max_tokens: int
    limit_s: float = CALL_SECONDS
    started: float = field(default_factory=lambda: time.monotonic())
    attempts: int = 0
    waited_s: float = 0.0
    category: ChatCategory = ChatCategory.UNKNOWN
    last_error: BaseException | None = None
    asked_s: float | None = None
    stopped: str = ""
    constrained: bool = False
