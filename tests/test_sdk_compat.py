"""The provider libraries installed must accept what the application sends.

Every other test puts a stand-in where the provider's client would be, so
a library release that drops a parameter passes the whole suite and then
fails every real call. That happened: from version 1.0 the Anthropic
library's `messages.create` takes no `temperature`, the application sent
one on every call, and a fresh install — which took the newest library —
could not get a single reply from the model. The application no longer
sends a sampling parameter to Anthropic at all (API version 2026-10-21
refuses one), and these tests fail, naming the parameter, if an installed
library stops accepting any argument the application builds.

A signature is not a reply, though: the same move passed these tests in an
environment where every *successful* reply then failed to decode. So one
class here sends each library's real client over HTTP to a stand-in
provider on 127.0.0.1 and reads what comes back — the nearest thing to a
real call the suite has. It is still not one.
"""

from __future__ import annotations

import gzip
import inspect
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import anthropic
import openai
import pytest
from anthropic.resources.messages import AsyncMessages, Messages
from openai.resources.chat.completions import AsyncCompletions, Completions

from elenchus import answer_format
from elenchus.llm_client import ChatCategory, _ProviderAdapter
from elenchus.opponent import Opponent

MESSAGES = [{"role": "user", "content": "Reply with the single word: ok"}]
SAMPLING = {"temperature", "top_p", "top_k"}


def _sent(protocol: str, temperature: float | None = None, *, formatted: bool = False) -> dict:
    """The arguments of a call as the application builds them — with
    the opponent's answer format when `formatted` (answer_format.py)."""
    return _ProviderAdapter(protocol=protocol).build_kwargs(
        model="a-model",
        messages=MESSAGES,
        system="A system prompt.",
        max_tokens=8,
        temperature=temperature,
        output_schema=answer_format.SCHEMA if formatted else None,
    )


def _refused(method, kwargs: dict) -> list[str]:
    """The arguments `method` has no parameter for."""
    params = inspect.signature(method).parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return []
    return sorted(k for k in kwargs if k not in params)


class TestWhatWeSendIsAccepted:
    @pytest.mark.parametrize("configured", [None, 1.0, 0.2])
    def test_no_sampling_parameter_goes_to_anthropic(self, configured):
        """Not even the default value: on API version 2026-10-21 a request
        that carries one is refused on every model."""
        assert not SAMPLING & set(_sent("anthropic", configured))

    @pytest.mark.parametrize("method", [Messages.create, AsyncMessages.create])
    @pytest.mark.parametrize("formatted", [False, True])
    def test_the_anthropic_library(self, method, formatted):
        refused = _refused(method, _sent("anthropic", formatted=formatted))
        assert not refused, (
            f"anthropic {anthropic.__version__} has no parameter for {refused}: every call "
            "to the model would fail. Keep the library at a version that accepts them "
            "(pyproject.toml), or change what the application sends."
        )

    @pytest.mark.parametrize("method", [Completions.create, AsyncCompletions.create])
    @pytest.mark.parametrize("configured", [None, 0.2])
    @pytest.mark.parametrize("formatted", [False, True])
    def test_the_openai_library(self, method, configured, formatted):
        refused = _refused(method, _sent("openai", configured, formatted=formatted))
        assert not refused, (
            f"openai {openai.__version__} has no parameter for {refused}: every call "
            "through an OpenAI-compatible provider would fail."
        )


class TestRepliesCanBeRead:
    """`server._reply_decoding_problem`: an old `brotli` beside the 2.x
    library makes every successful reply unreadable, and nothing but a
    real call shows it."""

    def _installed(self, monkeypatch, **versions):
        import elenchus.server as srv

        monkeypatch.setattr(srv, "_installed_version", lambda name: versions.get(name))
        return srv

    def test_an_old_brotli_beside_the_new_http_layer_is_a_problem(self, monkeypatch):
        srv = self._installed(monkeypatch, brotli="1.1.0", httpx2="2.18.1")
        problem = srv._reply_decoding_problem()
        assert problem and "1.1.0" in problem and "1.2.0" in problem and problem.endswith(".")

    @pytest.mark.parametrize(
        "versions",
        [
            {"brotli": "1.2.0", "httpx2": "2.18.1"},
            {"brotli": "1.3.5", "httpx2": "2.18.1"},
            {"brotli": "2.0.0", "httpx2": "2.18.1"},
            {"httpx2": "2.18.1"},  # no brotli at all: nothing compressed that way
            {"brotli": "1.1.0"},  # the old HTTP layer reads it with an old brotli
            {"brotli": "not-a-version", "httpx2": "2.18.1"},
            {},
        ],
    )
    def test_everything_else_is_fine(self, monkeypatch, versions):
        assert self._installed(monkeypatch, **versions)._reply_decoding_problem() is None

    def test_startup_reports_it_as_critical_and_carries_on(self, monkeypatch, caplog):
        from elenchus import alerting

        srv = self._installed(monkeypatch, brotli="1.1.0", httpx2="2.18.1")
        seen = []
        monkeypatch.setattr(alerting, "dispatch", lambda alert: seen.append(alert) or True)
        with caplog.at_level("ERROR", logger="elenchus.server"):
            assert srv._check_reply_decoding() is False
        assert [r.levelname for r in caplog.records] == ["ERROR"]
        assert [a.category for a in seen] == ["provider_library.brotli_too_old"]
        assert seen[0].severity is alerting.Severity.CRITICAL

        def boom(alert):
            raise RuntimeError("no channel")

        monkeypatch.setattr(alerting, "dispatch", boom)
        assert srv._check_reply_decoding() is False

    def test_startup_says_nothing_when_all_is_well(self, monkeypatch, caplog):
        srv = self._installed(monkeypatch, httpx2="2.18.1")
        with caplog.at_level("INFO", logger="elenchus.server"):
            assert srv._check_reply_decoding() is True
        assert not caplog.records

    def test_this_environment_can_read_replies(self):
        """The environment the suite runs in: if this fails, the message
        says what to do about the `brotli` installed here."""
        import elenchus.server as srv

        assert srv._reply_decoding_problem() is None, srv._reply_decoding_problem()


class TestTheRequirement:
    @pytest.mark.parametrize(("library", "first_major"), [("anthropic", 2), ("openai", 3)])
    def test_one_major_of_a_provider_library_at_a_time(self, library, first_major):
        """A fresh install takes the newest library the project allows, so
        the allowance must never reach a major nobody has tried. Anthropic:
        2.0.0 is the first release that sends API version 2026-10-21.
        OpenAI: 3.0.0 is the first on the HTTP layer the Anthropic library
        uses too (`httpx2`), so the one check of whether replies can be
        read (`server._reply_decoding_problem`) covers both."""
        pyproject = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
        spec = re.search(rf'"{library}([^"]*)"', pyproject).group(1).replace(" ", "")
        lower = re.search(r">=(\d+)", spec)
        upper = re.search(r"<(\d+)", spec)
        assert lower and upper, f"{library}{spec}"
        assert int(upper.group(1)) == int(lower.group(1)) + 1, f"{library}{spec}"
        assert int(lower.group(1)) >= first_major, f"{library}{spec}"


# ── A round trip over HTTP ───────────────────────────────────────────

_REPLY = {
    "openai": {
        "id": "chatcmpl-stand-in-0001",
        "object": "chat.completion",
        "created": 1797033600,
        "model": "stand-in-2026-01-01",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "ok"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 1, "total_tokens": 12},
    },
    "anthropic": {
        "id": "msg_stand_in_0001",
        "type": "message",
        "role": "assistant",
        "model": "stand-in-2026-01-01",
        "content": [{"type": "text", "text": "ok"}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 11, "output_tokens": 1},
    },
}
_REFUSALS = {
    ("openai", "refused-key"): (
        401,
        {
            "error": {
                "message": "Incorrect API key provided.",
                "type": "invalid_request_error",
                "param": None,
                "code": "invalid_api_key",
            }
        },
    ),
    ("openai", "too-long"): (
        400,
        {
            "error": {
                "message": "This model's maximum context length is 8192 tokens. "
                "However, your messages resulted in 9000 tokens.",
                "type": "invalid_request_error",
                "param": "messages",
                "code": "context_length_exceeded",
            }
        },
    ),
    ("anthropic", "refused-key"): (
        401,
        {
            "type": "error",
            "error": {"type": "authentication_error", "message": "invalid x-api-key"},
        },
    ),
}


_BUSY = {
    "openai": {
        "error": {
            "message": "Rate limit reached for requests.",
            "type": "requests",
            "param": None,
            "code": "rate_limit_exceeded",
        }
    },
    "anthropic": {
        "type": "error",
        "error": {"type": "rate_limit_error", "message": "Rate limited."},
    },
}


class _StandIn(BaseHTTPRequestHandler):
    """A provider that answers in each API's own shape. The model name in
    the request chooses the case; `seen` keeps what arrived."""

    protocol_version = "HTTP/1.1"
    seen: list[dict] = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        api = "anthropic" if self.path.endswith("/messages") else "openai"
        case = body.get("model", "")
        type(self).seen.append({"path": self.path, "body": body})
        if case == "slow":  # longer than the limit the test gives a request
            time.sleep(1.5)
        status, payload = _REFUSALS.get((api, case), (200, _REPLY[api]))
        wait_header = None
        if case.startswith("busy-"):  # busy-N: the first N requests are turned away
            asked_before = sum(1 for r in type(self).seen if r["body"].get("model") == case) - 1
            if case == "busy-long":
                status, payload, wait_header = 429, _BUSY[api], ("retry-after", "300")
            elif asked_before < int(case.split("-")[1]):
                status, payload, wait_header = 429, _BUSY[api], ("retry-after-ms", "20")
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if wait_header:
            self.send_header(*wait_header)
        if case == "compressed":
            data = gzip.compress(data)
            self.send_header("Content-Encoding", "gzip")
        elif case == "brotli":
            import brotli

            data = brotli.compress(data)
            self.send_header("Content-Encoding", "br")
        self.send_header("Content-Length", str(len(data)))
        try:
            self.end_headers()
            self.wfile.write(data)
        except OSError:  # the client stopped waiting — the point of the slow case
            pass


class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        """A client that stopped waiting resets its connection; that is
        a case under test, not something to print a traceback about."""


@pytest.fixture(scope="module")
def stand_in():
    server = _QuietServer(("127.0.0.1", 0), _StandIn)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


class TestARoundTripOverHttp:
    """The application's own client, the installed library, a socket, and
    a reply read back. Nothing leaves the machine and the key is made up."""

    @pytest.fixture(autouse=True)
    def _no_proxy(self, monkeypatch):
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.delenv(name, raising=False)
            monkeypatch.delenv(name.lower(), raising=False)
        _StandIn.seen.clear()

    def _ask(
        self,
        protocol: str,
        address: str,
        case: str,
        temperature: float | None = None,
        output_schema: dict | None = None,
    ):
        opponent = Opponent(
            model=case,
            api_key="sk-made-up-for-the-stand-in",
            base_url=f"{address}/v1" if protocol == "openai" else address,
            protocol=protocol,
            temperature=temperature,
        )
        opponent._llm_client.base_backoff_s = 0.0  # the stand-in asks for 20 ms; wait no longer
        extra = {} if output_schema is None else {"output_schema": output_schema}
        return opponent._llm_client.chat(
            MESSAGES, system="A system prompt.", max_tokens=8, **extra
        )

    @pytest.mark.parametrize("protocol", ["anthropic", "openai"])
    @pytest.mark.parametrize("case", ["plain", "compressed"])
    def test_a_reply_is_read(self, stand_in, protocol, case):
        result = self._ask(protocol, stand_in, case)
        assert result.category is ChatCategory.SUCCESS, result.error_message
        assert (result.text, result.prompt_tokens, result.completion_tokens) == ("ok", 11, 1)
        assert result.response_model == "stand-in-2026-01-01"
        assert result.request_id == _REPLY[protocol]["id"]
        assert result.attempts == 1 and len(_StandIn.seen) == 1

    @pytest.mark.parametrize("protocol", ["anthropic", "openai"])
    def test_a_brotli_reply_is_read_where_brotli_is_installed(self, stand_in, protocol):
        """The case that passed everything but a real call: with a
        `brotli` package installed the client asks for replies compressed
        that way, and one older than 1.2.0 cannot read them on the new
        HTTP layer. A fresh install has no `brotli` and skips this."""
        pytest.importorskip("brotli")
        result = self._ask(protocol, stand_in, "brotli")
        assert result.category is ChatCategory.SUCCESS, (
            f"{result.error_message} — see server._reply_decoding_problem()"
        )
        assert result.text == "ok"

    def test_what_reaches_an_openai_compatible_provider(self, stand_in):
        self._ask("openai", stand_in, "plain")
        (request,) = _StandIn.seen
        assert request["path"] == "/v1/chat/completions"
        assert sorted(request["body"]) == ["max_tokens", "messages", "model"]
        assert [m["role"] for m in request["body"]["messages"]] == ["system", "user"]
        # ... and a temperature only when an operator configured one
        result = self._ask("openai", stand_in, "plain", temperature=0.3)
        assert _StandIn.seen[-1]["body"]["temperature"] == 0.3 and result.temperature == 0.3

    def test_what_reaches_anthropic(self, stand_in):
        self._ask("anthropic", stand_in, "plain", temperature=0.3)
        (request,) = _StandIn.seen
        assert request["path"] == "/v1/messages"
        assert sorted(request["body"]) == ["max_tokens", "messages", "model", "system"]

    def test_the_answer_format_reaches_anthropic_as_structured_outputs(self, stand_in):
        """The opponent's answer format (answer_format.py), exactly as the
        API documents it: `output_config.format`, a JSON schema."""
        result = self._ask("anthropic", stand_in, "plain", output_schema=answer_format.SCHEMA)
        (request,) = _StandIn.seen
        assert request["body"]["output_config"] == {
            "format": {"type": "json_schema", "schema": answer_format.SCHEMA}
        }
        assert result.constrained is True and result.stop_reason == "end_turn"

    def test_the_answer_format_is_not_sent_to_an_openai_compatible_provider(self, stand_in):
        """Support varies by provider: the turn is recorded unconstrained
        and the prose-only count still watches it."""
        result = self._ask("openai", stand_in, "plain", output_schema=answer_format.SCHEMA)
        (request,) = _StandIn.seen
        assert sorted(request["body"]) == ["max_tokens", "messages", "model"]
        assert result.constrained is False and result.stop_reason == "stop"

    @pytest.mark.parametrize(
        ("protocol", "case", "category"),
        [
            ("openai", "refused-key", ChatCategory.AUTH_FAILURE),
            ("openai", "too-long", ChatCategory.TOKEN_OVERFLOW),
            ("anthropic", "refused-key", ChatCategory.AUTH_FAILURE),
        ],
    )
    def test_a_refusal_is_named(self, stand_in, protocol, case, category):
        result = self._ask(protocol, stand_in, case)
        assert result.category is category, result.error_message
        assert result.attempts == 1 and len(_StandIn.seen) == 1

    @pytest.mark.parametrize("protocol", ["anthropic", "openai"])
    def test_one_layer_of_retries(self, stand_in, protocol):
        """Seen from the provider's side: the requests that arrive are the
        attempts the application counts. With a library's own retries left
        on, the first case arrives as three requests and is recorded as
        one attempt, and the second as twelve requests recorded as four."""
        result = self._ask(protocol, stand_in, "busy-2")
        assert result.category is ChatCategory.SUCCESS, result.error_message
        assert result.attempts == len(_StandIn.seen) == 3

        _StandIn.seen.clear()
        result = self._ask(protocol, stand_in, "busy-99")
        assert result.category is ChatCategory.RATE_LIMIT
        assert result.attempts == len(_StandIn.seen) == 4

    @pytest.mark.parametrize("protocol", ["anthropic", "openai"])
    def test_a_long_wait_the_provider_asks_for_is_not_waited(self, stand_in, protocol):
        """`Retry-After: 300`. The Anthropic library, left to itself,
        waits the five minutes, twice per attempt."""
        began = time.monotonic()
        result = self._ask(protocol, stand_in, "busy-long")
        assert time.monotonic() - began < 5
        assert result.category is ChatCategory.RATE_LIMIT
        assert result.attempts == len(_StandIn.seen) == 1
        assert result.retry_after_s == 300.0 and result.waited_ms == 0

    @pytest.mark.parametrize("protocol", ["anthropic", "openai"])
    @pytest.mark.parametrize("awaited", [False, True])
    def test_a_provider_that_does_not_answer_is_given_up_on(self, stand_in, protocol, awaited):
        """The stand-in takes a second and a half over each request; a
        request is given 0.3 s and the whole call 1 s. Left to the
        libraries' own limit a request waits ten minutes."""
        import asyncio

        opponent = Opponent(
            model="slow",
            api_key="sk-made-up-for-the-stand-in",
            base_url=f"{stand_in}/v1" if protocol == "openai" else stand_in,
            protocol=protocol,
        )
        llm = opponent._llm_client
        llm.base_backoff_s, llm.min_attempt_s = 0.0, 0.0
        llm.request_timeout_s, llm.max_call_s = 0.3, 1.0
        began = time.monotonic()
        if awaited:
            result = asyncio.run(llm.achat(MESSAGES, max_tokens=8))
        else:
            result = llm.chat(MESSAGES, max_tokens=8)
        took = time.monotonic() - began
        assert result.category is ChatCategory.TIMEOUT, result.error_message
        assert took < 3.0, took
        assert 1 <= result.attempts <= 4
        assert result.attempts == len(_StandIn.seen)


class TestALimitIsTakenByTheLibraries:
    @pytest.mark.parametrize(
        "method",
        [Messages.create, AsyncMessages.create, Completions.create, AsyncCompletions.create],
    )
    def test_a_request_can_be_given_a_time_limit(self, method):
        """`LLMClient` passes `timeout=` with every request; a library
        that stopped taking one would fail every call."""
        assert not _refused(method, {"timeout": 60.0})
