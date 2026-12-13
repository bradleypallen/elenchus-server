"""Tests for `llm_client.py` — error classification and retry policy.

The classifier is exhaustive over the documented exception hierarchies
in `anthropic` and `openai`. Each test constructs a stub SDK client
whose `.messages.create` (Anthropic) or `.chat.completions.create`
(OpenAI) raises a specific exception type or returns a fake response,
then checks that the LLMClient produces the expected ChatResult and
respects the retry policy.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from elenchus.llm_client import (
    CALL_SECONDS,
    CALL_SECONDS_ENV,
    REQUEST_SECONDS,
    REQUEST_SECONDS_ENV,
    RETRYABLE,
    ChatCategory,
    ChatResult,
    LLMClient,
    _classify_bad_request_message,
    _classify_status_code,
    classify_exception,
    configured_limits,
    provider_forbids_retry,
    provider_retry_after,
)

# ─── Helpers ──────────────────────────────────────────────────────────


class _FakeUsage:
    def __init__(self, prompt: int, completion: int, anthropic: bool = True):
        if anthropic:
            self.input_tokens = prompt
            self.output_tokens = completion
        else:
            self.prompt_tokens = prompt
            self.completion_tokens = completion


def _anthropic_response(text: str, prompt: int = 50, completion: int = 25):
    """Build a fake Anthropic response shaped like a real `Message`."""
    block = MagicMock()
    block.text = text
    resp = MagicMock()
    resp.content = [block]
    resp.usage = _FakeUsage(prompt, completion, anthropic=True)
    return resp


def _openai_response(text: str, prompt: int = 50, completion: int = 25):
    """Build a fake OpenAI response shaped like a real `ChatCompletion`."""
    choice = MagicMock()
    choice.message.content = text
    resp = MagicMock()
    resp.choices = [choice]
    resp.usage = _FakeUsage(prompt, completion, anthropic=False)
    return resp


def _anthropic_client(side_effects: list):
    """Build a stub anthropic.Anthropic whose `.messages.create` walks
    through `side_effects` in order (responses or exceptions)."""
    client = MagicMock()
    client.messages.create.side_effect = side_effects
    return client


def _openai_client(side_effects: list):
    client = MagicMock()
    client.chat.completions.create.side_effect = side_effects
    return client


# ─── Classification: exception → category ─────────────────────────────


class TestClassifyAnthropicExceptions:
    """Each anthropic.* error class maps to the expected category."""

    def test_rate_limit(self):
        import anthropic

        # RateLimitError requires response/body in its constructor in 0.40+.
        # Construct without args by skipping __init__ via __new__.
        exc = anthropic.RateLimitError.__new__(anthropic.RateLimitError)
        Exception.__init__(exc, "429 too many requests")
        assert classify_exception(exc) == ChatCategory.RATE_LIMIT

    def test_authentication(self):
        import anthropic

        exc = anthropic.AuthenticationError.__new__(anthropic.AuthenticationError)
        Exception.__init__(exc, "invalid api key")
        assert classify_exception(exc) == ChatCategory.AUTH_FAILURE

    def test_permission_denied(self):
        import anthropic

        exc = anthropic.PermissionDeniedError.__new__(anthropic.PermissionDeniedError)
        Exception.__init__(exc, "forbidden")
        assert classify_exception(exc) == ChatCategory.AUTH_FAILURE

    def test_timeout(self):
        import anthropic

        exc = anthropic.APITimeoutError.__new__(anthropic.APITimeoutError)
        Exception.__init__(exc, "request timed out")
        assert classify_exception(exc) == ChatCategory.TIMEOUT

    def test_connection(self):
        import anthropic

        exc = anthropic.APIConnectionError.__new__(anthropic.APIConnectionError)
        Exception.__init__(exc, "could not connect")
        assert classify_exception(exc) == ChatCategory.NETWORK_ERROR

    def test_internal_server_error(self):
        import anthropic

        exc = anthropic.InternalServerError.__new__(anthropic.InternalServerError)
        Exception.__init__(exc, "500 internal server error")
        assert classify_exception(exc) == ChatCategory.PROVIDER_ERROR

    def test_bad_request_content_policy(self):
        import anthropic

        exc = anthropic.BadRequestError.__new__(anthropic.BadRequestError)
        Exception.__init__(exc, "content_policy violation: blocked")
        assert classify_exception(exc) == ChatCategory.CONTENT_POLICY

    def test_bad_request_token_overflow(self):
        import anthropic

        exc = anthropic.BadRequestError.__new__(anthropic.BadRequestError)
        Exception.__init__(exc, "maximum context length is 200000 tokens")
        assert classify_exception(exc) == ChatCategory.TOKEN_OVERFLOW

    def test_bad_request_generic(self):
        import anthropic

        exc = anthropic.BadRequestError.__new__(anthropic.BadRequestError)
        Exception.__init__(exc, "messages: at least one message is required")
        assert classify_exception(exc) == ChatCategory.BAD_REQUEST

    def test_not_found(self):
        import anthropic

        exc = anthropic.NotFoundError.__new__(anthropic.NotFoundError)
        Exception.__init__(exc, "model not found")
        assert classify_exception(exc) == ChatCategory.BAD_REQUEST


class TestClassifyOpenAIExceptions:
    """Same coverage on the OpenAI hierarchy."""

    def test_rate_limit(self):
        import openai

        exc = openai.RateLimitError.__new__(openai.RateLimitError)
        Exception.__init__(exc, "429")
        assert classify_exception(exc) == ChatCategory.RATE_LIMIT

    def test_authentication(self):
        import openai

        exc = openai.AuthenticationError.__new__(openai.AuthenticationError)
        Exception.__init__(exc, "401")
        assert classify_exception(exc) == ChatCategory.AUTH_FAILURE

    def test_timeout(self):
        import openai

        exc = openai.APITimeoutError.__new__(openai.APITimeoutError)
        Exception.__init__(exc, "timeout")
        assert classify_exception(exc) == ChatCategory.TIMEOUT

    def test_connection(self):
        import openai

        exc = openai.APIConnectionError.__new__(openai.APIConnectionError)
        Exception.__init__(exc, "connection refused")
        assert classify_exception(exc) == ChatCategory.NETWORK_ERROR

    def test_internal_server_error(self):
        import openai

        exc = openai.InternalServerError.__new__(openai.InternalServerError)
        Exception.__init__(exc, "500")
        assert classify_exception(exc) == ChatCategory.PROVIDER_ERROR


class TestClassifyStandalone:
    """Standalone helpers."""

    def test_unknown_exception(self):
        assert classify_exception(RuntimeError("???")) == ChatCategory.UNKNOWN

    def test_builtin_timeout_error(self):
        assert classify_exception(TimeoutError("os timeout")) == ChatCategory.TIMEOUT

    def test_status_429_to_rate_limit(self):
        assert _classify_status_code(429, "") == ChatCategory.RATE_LIMIT

    def test_status_503_to_provider_error(self):
        assert _classify_status_code(503, "") == ChatCategory.PROVIDER_ERROR

    def test_status_401_to_auth(self):
        assert _classify_status_code(401, "") == ChatCategory.AUTH_FAILURE

    def test_status_400_with_token_message(self):
        assert _classify_status_code(400, "context_length exceeded") == ChatCategory.TOKEN_OVERFLOW

    def test_status_404_to_bad_request(self):
        assert _classify_status_code(404, "") == ChatCategory.BAD_REQUEST

    def test_bad_request_message_safety_keyword(self):
        assert (
            _classify_bad_request_message("refused due to safety policy")
            == ChatCategory.CONTENT_POLICY
        )

    def test_bad_request_message_token_keyword(self):
        assert (
            _classify_bad_request_message("too many tokens in prompt")
            == ChatCategory.TOKEN_OVERFLOW
        )


class TestRetryablePartition:
    """The retryable set is exactly: rate_limit, provider_error,
    timeout, network_error. Everything else is non-retryable so a
    deterministic failure surfaces immediately."""

    def test_retryable_set(self):
        assert {
            ChatCategory.RATE_LIMIT,
            ChatCategory.PROVIDER_ERROR,
            ChatCategory.TIMEOUT,
            ChatCategory.NETWORK_ERROR,
        } == RETRYABLE

    @pytest.mark.parametrize(
        "category",
        [
            ChatCategory.SUCCESS,
            ChatCategory.AUTH_FAILURE,
            ChatCategory.CONTENT_POLICY,
            ChatCategory.TOKEN_OVERFLOW,
            ChatCategory.BAD_REQUEST,
            ChatCategory.UNKNOWN,
        ],
    )
    def test_non_retryable_categories(self, category):
        assert category not in RETRYABLE


# ─── Sync chat: end-to-end ────────────────────────────────────────────


class TestSyncChat:
    def test_success_returns_text_and_tokens(self):
        client = _anthropic_client([_anthropic_response("hello", prompt=42, completion=7)])
        llm = LLMClient(protocol="anthropic", model="claude-opus-4-6", sync_client=client)
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert result.ok
        assert result.text == "hello"
        assert result.prompt_tokens == 42
        assert result.completion_tokens == 7
        assert result.attempts == 1
        assert result.model == "claude-opus-4-6"
        assert result.category == ChatCategory.SUCCESS

    def test_openai_protocol_extracts_message_content(self):
        client = _openai_client([_openai_response("hi there", prompt=10, completion=3)])
        llm = LLMClient(protocol="openai", model="gpt-4", sync_client=client)
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert result.text == "hi there"
        assert result.prompt_tokens == 10
        assert result.completion_tokens == 3

    def test_auth_failure_does_not_retry(self):
        import anthropic

        auth_err = anthropic.AuthenticationError.__new__(anthropic.AuthenticationError)
        Exception.__init__(auth_err, "invalid api key")
        client = _anthropic_client([auth_err, auth_err, auth_err])
        llm = LLMClient(
            protocol="anthropic",
            model="claude-opus-4-6",
            sync_client=client,
            max_attempts=3,
            base_backoff_s=0,
        )
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert result.category == ChatCategory.AUTH_FAILURE
        assert result.attempts == 1, "auth failure should not retry"
        # SDK was called exactly once.
        assert client.messages.create.call_count == 1

    def test_rate_limit_retries_then_succeeds(self):
        import anthropic

        rl = anthropic.RateLimitError.__new__(anthropic.RateLimitError)
        Exception.__init__(rl, "429")
        client = _anthropic_client([rl, rl, _anthropic_response("recovered")])
        llm = LLMClient(
            protocol="anthropic",
            model="claude-opus-4-6",
            sync_client=client,
            max_attempts=3,
            base_backoff_s=0,
        )
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert result.ok
        assert result.text == "recovered"
        assert result.attempts == 3

    def test_rate_limit_exhausts_attempts(self):
        import anthropic

        rl = anthropic.RateLimitError.__new__(anthropic.RateLimitError)
        Exception.__init__(rl, "429")
        client = _anthropic_client([rl, rl, rl])
        llm = LLMClient(
            protocol="anthropic",
            model="claude-opus-4-6",
            sync_client=client,
            max_attempts=3,
            base_backoff_s=0,
        )
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert result.category == ChatCategory.RATE_LIMIT
        assert result.attempts == 3
        assert result.error_message == "429"
        assert result.exception_type == "RateLimitError"

    def test_missing_sync_client_returns_error_result(self):
        llm = LLMClient(protocol="anthropic", model="x", sync_client=None)
        result = llm.chat([])
        assert not result.ok
        assert result.category == ChatCategory.BAD_REQUEST
        assert "no sync_client" in result.error_message


# ─── Async chat ───────────────────────────────────────────────────────


def _async_anthropic_response(text: str, prompt: int = 5, completion: int = 3):
    resp = _anthropic_response(text, prompt=prompt, completion=completion)

    async def call(**kwargs):
        return resp

    return call


def _async_raises(exc):
    async def call(**kwargs):
        raise exc

    return call


class _AsyncAnthropic:
    """Stub that supports `.messages.create(...)` returning an awaitable."""

    def __init__(self, side_effects: list):
        self._side_effects = list(side_effects)
        self.messages = self  # so `.messages.create` works
        self.call_count = 0

    async def create(self, **kwargs):
        self.call_count += 1
        eff = self._side_effects.pop(0)
        if isinstance(eff, BaseException):
            raise eff
        return eff


class TestAsyncChat:
    """Async path mirrors sync. We use `asyncio.run` here rather than
    a pytest-asyncio plugin so the suite has zero extra test deps."""

    def test_success(self):
        import asyncio

        client = _AsyncAnthropic([_anthropic_response("async hello", prompt=8, completion=4)])
        llm = LLMClient(
            protocol="anthropic",
            model="claude-opus-4-6",
            async_client=client,
            base_backoff_s=0,
        )
        result = asyncio.run(llm.achat([{"role": "user", "content": "hi"}]))
        assert result.ok
        assert result.text == "async hello"
        assert result.prompt_tokens == 8

    def test_rate_limit_retries(self):
        import asyncio

        import anthropic

        rl = anthropic.RateLimitError.__new__(anthropic.RateLimitError)
        Exception.__init__(rl, "429")
        client = _AsyncAnthropic([rl, _anthropic_response("recovered")])
        llm = LLMClient(
            protocol="anthropic",
            model="claude-opus-4-6",
            async_client=client,
            max_attempts=3,
            base_backoff_s=0,
        )
        result = asyncio.run(llm.achat([{"role": "user", "content": "hi"}]))
        assert result.ok
        assert result.text == "recovered"
        assert result.attempts == 2

    def test_auth_failure_not_retried(self):
        import asyncio

        import anthropic

        auth_err = anthropic.AuthenticationError.__new__(anthropic.AuthenticationError)
        Exception.__init__(auth_err, "401")
        client = _AsyncAnthropic([auth_err])
        llm = LLMClient(
            protocol="anthropic",
            model="claude-opus-4-6",
            async_client=client,
            max_attempts=3,
            base_backoff_s=0,
        )
        result = asyncio.run(llm.achat([{"role": "user", "content": "hi"}]))
        assert result.category == ChatCategory.AUTH_FAILURE
        assert result.attempts == 1

    def test_missing_async_client(self):
        import asyncio

        llm = LLMClient(protocol="anthropic", model="x", async_client=None)
        result = asyncio.run(llm.achat([]))
        assert result.category == ChatCategory.BAD_REQUEST


# ─── Backoff timing ───────────────────────────────────────────────────


class TestBackoff:
    def test_backoff_progression(self):
        llm = LLMClient(
            protocol="anthropic",
            model="x",
            sync_client=MagicMock(),
            base_backoff_s=1.0,
            max_backoff_s=8.0,
        )
        assert llm._backoff_for(1) == 1.0
        assert llm._backoff_for(2) == 2.0
        assert llm._backoff_for(3) == 4.0
        assert llm._backoff_for(4) == 8.0
        # Capped.
        assert llm._backoff_for(10) == 8.0

    def test_zero_base_backoff_is_zero(self):
        llm = LLMClient(
            protocol="anthropic", model="x", sync_client=MagicMock(), base_backoff_s=0.0
        )
        assert llm._backoff_for(1) == 0.0
        assert llm._backoff_for(5) == 0.0


# ─── ChatResult shape ─────────────────────────────────────────────────


class TestChatResult:
    def test_ok_property(self):
        assert ChatResult(category=ChatCategory.SUCCESS).ok is True
        assert ChatResult(category=ChatCategory.RATE_LIMIT).ok is False

    def test_total_tokens(self):
        r = ChatResult(category=ChatCategory.SUCCESS, prompt_tokens=42, completion_tokens=8)
        assert r.total_tokens == 50

    def test_total_tokens_defaults_to_zero(self):
        r = ChatResult(category=ChatCategory.AUTH_FAILURE)
        assert r.total_tokens == 0


class TestConfiguration:
    def test_negative_max_attempts_raises(self):
        with pytest.raises(ValueError):
            LLMClient(protocol="anthropic", model="x", max_attempts=0)

    def test_negative_base_backoff_raises(self):
        with pytest.raises(ValueError):
            LLMClient(protocol="anthropic", model="x", base_backoff_s=-1.0)

    def test_negative_total_wait_raises(self):
        with pytest.raises(ValueError):
            LLMClient(protocol="anthropic", model="x", max_total_wait_s=-1.0)


# ─── One layer of retries ─────────────────────────────────────────────


def _refusal(kind: str = "RateLimitError", **headers: str):
    """A provider exception as the library raises it, with the reply's
    headers on it — where a `Retry-After` is read from."""
    import anthropic

    cls = getattr(anthropic, kind)
    exc = cls.__new__(cls)
    Exception.__init__(exc, "429")
    if headers:
        exc.response = SimpleNamespace(
            headers={k.replace("_", "-"): v for k, v in headers.items()}
        )
    return exc


class TestWhatTheProviderAskedFor:
    @pytest.mark.parametrize(
        ("headers", "seconds"),
        [
            ({"retry_after": "20"}, 20.0),
            ({"retry_after": "2.5"}, 2.5),
            ({"retry_after_ms": "1500"}, 1.5),
            ({"retry_after_ms": "1500", "retry_after": "9"}, 1.5),  # the finer one wins
            ({"retry_after_ms": "soon", "retry_after": "9"}, 9.0),  # ... unless it says nothing
        ],
    )
    def test_a_wait_is_read(self, headers, seconds):
        assert provider_retry_after(_refusal(**headers)) == seconds

    @pytest.mark.parametrize(
        "headers",
        [
            {},
            {"retry_after": "0"},
            {"retry_after": "-3"},
            {"retry_after": "nan"},
            {"retry_after": "inf"},
            {"retry_after": "in a while"},
            {"retry_after": "Wed, 21 Oct 2015 07:28:00 GMT"},  # a date already past
            {"x_should_retry": "true"},
        ],
    )
    def test_nothing_usable_is_no_wait(self, headers):
        assert provider_retry_after(_refusal(**headers)) is None

    def test_a_date_is_read_as_the_time_until_it(self):
        from datetime import UTC, datetime, timedelta
        from email.utils import format_datetime

        at = format_datetime(datetime.now(UTC) + timedelta(seconds=40), usegmt=True)
        assert 37 < provider_retry_after(_refusal(retry_after=at)) <= 40

    def test_an_exception_without_a_reply(self):
        assert provider_retry_after(ConnectionError("no route")) is None
        assert provider_forbids_retry(ConnectionError("no route")) is False

    def test_the_providers_own_word_against_retrying(self):
        assert provider_forbids_retry(_refusal(x_should_retry="false")) is True
        assert provider_forbids_retry(_refusal(x_should_retry="true")) is False
        assert provider_forbids_retry(_refusal(retry_after="3")) is False


class TestOneLayerOfRetries:
    """The waits of one call: the application's own 1, 2, 4 seconds, or
    what the provider asked when that is longer — and never more than
    thirty seconds in all, whatever the provider asked."""

    @pytest.fixture
    def slept(self, monkeypatch):
        import elenchus.llm_client as mod

        waits: list[float] = []
        monkeypatch.setattr(mod.time, "sleep", lambda s: waits.append(s))

        async def _async_sleep(s):
            waits.append(s)

        monkeypatch.setattr(mod.asyncio, "sleep", _async_sleep)
        return waits

    def _llm(self, side_effects, **kwargs):
        client = _anthropic_client(side_effects)
        return LLMClient(protocol="anthropic", model="m", sync_client=client, **kwargs), client

    def test_four_requests_and_seven_seconds_by_default(self, slept):
        llm, client = self._llm([_refusal()] * 4)
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert slept == [1.0, 2.0, 4.0]
        assert (result.attempts, client.messages.create.call_count) == (4, 4)
        assert (result.waited_ms, result.retry_after_s) == (7000, None)
        assert result.error_message == "429"  # the library's own words, nothing added

    def test_a_short_wait_asked_for_is_waited(self, slept):
        llm, client = self._llm([_refusal(retry_after="5"), _anthropic_response("ok")])
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert result.ok and slept == [5.0]
        assert (result.attempts, result.waited_ms) == (2, 5000)

    def test_never_sooner_than_its_own_backoff(self, slept):
        llm, _ = self._llm([_refusal(retry_after_ms="50")] * 4)
        llm.chat([{"role": "user", "content": "hi"}])
        assert slept == [1.0, 2.0, 4.0]

    def test_a_wait_that_would_not_fit_is_not_begun(self, slept):
        """Asked for 20 s each time: the first fits in the 30, a second
        would not — two requests, twenty seconds, and it says why."""
        llm, client = self._llm([_refusal(retry_after="20")] * 4)
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert slept == [20.0]
        assert (result.attempts, client.messages.create.call_count) == (2, 2)
        assert (result.waited_ms, result.retry_after_s) == (20000, 20.0)
        assert result.category == ChatCategory.RATE_LIMIT
        assert "asked to wait 20 s" in result.error_message and "30 s" in result.error_message

    @pytest.mark.parametrize("asked", ["45", "300", "86400"])
    def test_a_long_wait_asked_for_ends_the_call_at_once(self, slept, asked):
        llm, client = self._llm([_refusal(retry_after=asked)] * 4)
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert slept == []
        assert (result.attempts, client.messages.create.call_count) == (1, 1)
        assert result.retry_after_s == float(asked) and result.waited_ms == 0

    def test_the_provider_saying_not_to_retry_ends_it_too(self, slept):
        llm, client = self._llm([_refusal("InternalServerError", x_should_retry="false")] * 4)
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert slept == [] and result.attempts == 1
        assert result.category == ChatCategory.PROVIDER_ERROR
        assert "would not help" in result.error_message

    @pytest.mark.parametrize("asked", [None, "0.2", "3", "7", "9.5", "10", "14", "16", "29", "31"])
    def test_the_waits_never_add_up_to_more_than_the_limit(self, slept, asked):
        headers = {"retry_after": asked} if asked else {}
        llm, client = self._llm([_refusal(**headers)] * 4)
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert sum(slept) <= 30.0
        assert result.waited_ms == int(sum(slept) * 1000)
        assert result.attempts == client.messages.create.call_count == len(slept) + 1

    def test_the_limit_is_the_clients_own(self, slept):
        llm, _ = self._llm([_refusal(retry_after="20")] * 4, max_total_wait_s=60.0)
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert slept == [20.0, 20.0, 20.0] and result.attempts == 4

    def test_the_async_path_does_the_same(self, slept):
        import asyncio

        client = _AsyncAnthropic([_refusal(retry_after="20")] * 4)
        llm = LLMClient(protocol="anthropic", model="m", async_client=client)
        result = asyncio.run(llm.achat([{"role": "user", "content": "hi"}]))
        assert slept == [20.0]
        assert (result.attempts, client.call_count, result.retry_after_s) == (2, 2, 20.0)

        client = _AsyncAnthropic([_refusal(), _refusal(), _anthropic_response("ok")])
        llm = LLMClient(protocol="anthropic", model="m", async_client=client)
        slept.clear()
        result = asyncio.run(llm.achat([{"role": "user", "content": "hi"}]))
        assert result.ok and slept == [1.0, 2.0]
        assert (result.attempts, result.waited_ms) == (3, 3000)

    def test_what_is_logged_for_a_call_that_ended_early(self, slept, caplog):
        llm, _ = self._llm([_refusal(retry_after="300")] * 4)
        with caplog.at_level("INFO", logger="elenchus.llm_client"):
            llm.chat([{"role": "user", "content": "hi"}])
        (line,) = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
        assert "attempts=1" in line and "waited_ms=0" in line and "retry_after_s=300.0" in line
        assert "asked to wait 300 s" in line


class TestTheLibrariesMakeNoRetriesOfTheirOwn:
    @pytest.mark.parametrize("protocol", ["anthropic", "openai"])
    def test_every_client_is_built_that_way(self, protocol):
        from elenchus.opponent import Opponent

        opponent = Opponent(
            model="m", api_key="sk-made-up", base_url="http://127.0.0.1:9", protocol=protocol
        )
        assert opponent.client.max_retries == 0
        assert opponent.async_client.max_retries == 0
        opponent.reconfigure(model="another")  # a settings change builds them again
        assert opponent.client.max_retries == 0
        assert opponent.async_client.max_retries == 0


# ─── How long a call may take ─────────────────────────────────────────


class _Clock:
    """A clock a test moves: requests take what a test says they take,
    and sleeping passes the time without spending it."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _TimedClient:
    """A provider client whose requests each take a given time and then
    reply or fail; it keeps the `timeout` each one was given."""

    def __init__(self, clock: _Clock, steps: list[tuple[float, object]]):
        self.clock = clock
        self.steps = list(steps)
        self.given: list[float] = []
        self.messages = self
        self.chat = self
        self.completions = self

    def create(self, *, timeout, **kwargs):
        self.given.append(round(timeout, 3))
        took, outcome = self.steps.pop(0)
        self.clock.now += took
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _timed_out():
    import anthropic

    exc = anthropic.APITimeoutError.__new__(anthropic.APITimeoutError)
    Exception.__init__(exc, "Request timed out.")
    return exc


class TestHowLongACallMayTake:
    """One request: 60 seconds. A whole call, every request and every
    wait: 90. The numbers are from use — the longest of 102 real calls
    took 21 s — and from the reverse proxy, which waits 120."""

    @pytest.fixture
    def clock(self, monkeypatch):
        import elenchus.llm_client as mod

        c = _Clock()
        monkeypatch.setattr(mod.time, "monotonic", c.monotonic)
        monkeypatch.setattr(mod.time, "sleep", c.sleep)
        return c

    def _llm(self, clock, steps, protocol="anthropic", **kwargs):
        client = _TimedClient(clock, steps)
        return LLMClient(protocol=protocol, model="m", sync_client=client, **kwargs), client

    def test_the_defaults(self):
        llm = LLMClient(protocol="anthropic", model="m")
        assert (llm.request_timeout_s, llm.max_call_s) == (60.0, 90.0)
        assert (REQUEST_SECONDS, CALL_SECONDS) == (60.0, 90.0)

    @pytest.mark.parametrize("protocol", ["anthropic", "openai"])
    def test_a_request_is_given_its_limit(self, clock, protocol):
        reply = _anthropic_response("ok") if protocol == "anthropic" else _openai_response("ok")
        llm, client = self._llm(clock, [(8.0, reply)], protocol=protocol)
        assert llm.chat([{"role": "user", "content": "hi"}]).ok
        assert client.given == [60.0]

    def test_a_request_that_hangs_is_cut_and_the_next_gets_what_is_left(self, clock):
        """Cut at 60 s, a 1-second wait, and the second request has the
        other 29 — a normal turn takes about 9, so it is answered at 70."""
        llm, client = self._llm(clock, [(60.0, _timed_out()), (9.0, _anthropic_response("ok"))])
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert result.ok and result.attempts == 2
        assert client.given == [60.0, 29.0]
        assert (result.latency_ms, result.waited_ms) == (70000, 1000)

    def test_a_provider_that_never_answers_is_given_up_on_at_ninety_seconds(self, clock):
        llm, client = self._llm(clock, [(60.0, _timed_out()), (29.0, _timed_out())] * 2)
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert result.category == ChatCategory.TIMEOUT
        assert (result.attempts, client.given) == (2, [60.0, 29.0])
        assert result.latency_ms == 90000
        assert "90 s of the 90 s a call may take were used" in result.error_message

    def test_no_request_is_begun_with_only_seconds_left(self, clock):
        llm, client = self._llm(clock, [(86.0, _refusal("InternalServerError"))] * 4)
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert (result.attempts, client.given) == (1, [60.0])
        assert "86 s of the 90 s" in result.error_message

    def test_quick_failures_are_still_four_requests_and_seven_seconds(self, clock):
        llm, client = self._llm(clock, [(0.2, _refusal())] * 4)
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert result.attempts == 4 and result.waited_ms == 7000
        assert client.given == [60.0, 60.0, 60.0, 60.0]
        assert result.error_message == "429"  # ran out of requests, not of time

    def test_one_call_can_be_given_an_earlier_end(self, clock):
        """The rolling summary's: 20 seconds."""
        llm, client = self._llm(clock, [(20.0, _timed_out())] * 4)
        result = llm.chat([{"role": "user", "content": "hi"}], max_call_s=20.0)
        assert (result.attempts, client.given, result.latency_ms) == (1, [20.0], 20000)
        # ... never a later one than the client's own
        llm, client = self._llm(clock, [(1.0, _anthropic_response("ok"))])
        llm.chat([{"role": "user", "content": "hi"}], max_call_s=500.0)
        assert client.given == [60.0]

    def test_the_limits_are_the_clients_own(self, clock):
        llm, client = self._llm(
            clock,
            [(30.0, _timed_out()), (14.0, _timed_out())] * 2,
            request_timeout_s=30.0,
            max_call_s=45.0,
        )
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert (client.given, result.latency_ms) == ([30.0, 14.0], 45000)

    def test_the_awaited_path_has_a_wall_clock_behind_the_librarys_timeout(self, monkeypatch):
        """A reply that trickles in keeps a read timeout from ever firing.
        Here the "library" ignores its timeout altogether."""
        import asyncio
        import time

        import elenchus.llm_client as mod

        monkeypatch.setattr(mod, "_ASYNC_GRACE_S", 0.05)

        class _Deaf:
            def __init__(self):
                self.messages = self
                self.given = []

            async def create(self, *, timeout, **kwargs):
                self.given.append(timeout)
                await asyncio.sleep(30)

        client = _Deaf()
        llm = LLMClient(
            protocol="anthropic",
            model="m",
            async_client=client,
            request_timeout_s=0.1,
            max_call_s=0.4,
            base_backoff_s=0,
        )
        llm.min_attempt_s = 0.0
        began = time.monotonic()
        result = asyncio.run(llm.achat([{"role": "user", "content": "hi"}]))
        assert time.monotonic() - began < 2.0
        assert result.category == ChatCategory.TIMEOUT
        assert 1 <= result.attempts <= 4 and len(client.given) == result.attempts

    @pytest.mark.parametrize("bad", [(0, 90), (60, 0), (-1, 90)])
    def test_a_limit_must_be_above_zero(self, bad):
        with pytest.raises(ValueError):
            LLMClient(protocol="anthropic", model="x", request_timeout_s=bad[0], max_call_s=bad[1])


class TestTheLimitsAsConfigured:
    def test_unset_is_the_defaults(self):
        assert configured_limits({}) == {
            "request_seconds": 60.0,
            "call_seconds": 90.0,
            "problems": [],
        }

    def test_a_shorter_proxy_needs_shorter_limits(self):
        """A reverse proxy that waits 60 seconds (nginx's own default)."""
        got = configured_limits({REQUEST_SECONDS_ENV: "30", CALL_SECONDS_ENV: " 50 "})
        assert (got["request_seconds"], got["call_seconds"], got["problems"]) == (30.0, 50.0, [])

    @pytest.mark.parametrize("value", ["soon", "0", "-5", "nan", "inf", "60s"])
    def test_what_is_not_a_number_of_seconds_is_not_used(self, value):
        got = configured_limits({CALL_SECONDS_ENV: value})
        assert got["call_seconds"] == 90.0 and got["request_seconds"] == 60.0
        (problem,) = got["problems"]
        assert CALL_SECONDS_ENV in problem and repr(value) in problem and "90 seconds" in problem

    def test_the_opponent_builds_its_client_with_them(self, monkeypatch):
        from elenchus.opponent import Opponent

        monkeypatch.setenv(REQUEST_SECONDS_ENV, "30")
        monkeypatch.setenv(CALL_SECONDS_ENV, "50")
        opponent = Opponent(model="m", api_key="sk-made-up", base_url="http://127.0.0.1:9")
        assert (opponent._llm_client.request_timeout_s, opponent._llm_client.max_call_s) == (
            30.0,
            50.0,
        )
