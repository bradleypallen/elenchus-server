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
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import anthropic
import openai
import pytest
from anthropic.resources.messages import AsyncMessages, Messages
from openai.resources.chat.completions import AsyncCompletions, Completions

from elenchus.llm_client import _ProviderAdapter

MESSAGES = [{"role": "user", "content": "Reply with the single word: ok"}]
SAMPLING = {"temperature", "top_p", "top_k"}


def _sent(protocol: str, temperature: float | None = None) -> dict:
    """The arguments of a call as the application builds them."""
    return _ProviderAdapter(protocol=protocol).build_kwargs(
        model="a-model",
        messages=MESSAGES,
        system="A system prompt.",
        max_tokens=8,
        temperature=temperature,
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
    def test_the_anthropic_library(self, method):
        refused = _refused(method, _sent("anthropic"))
        assert not refused, (
            f"anthropic {anthropic.__version__} has no parameter for {refused}: every call "
            "to the model would fail. Keep the library at a version that accepts them "
            "(pyproject.toml), or change what the application sends."
        )

    @pytest.mark.parametrize("method", [Completions.create, AsyncCompletions.create])
    @pytest.mark.parametrize("configured", [None, 0.2])
    def test_the_openai_library(self, method, configured):
        refused = _refused(method, _sent("openai", configured))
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
    def test_one_major_of_the_anthropic_library_at_a_time(self):
        """A fresh install takes the newest library the project allows, so
        the allowance must never reach a major nobody has tried."""
        pyproject = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
        spec = re.search(r'"anthropic([^"]*)"', pyproject).group(1).replace(" ", "")
        lower = re.search(r">=(\d+)", spec)
        upper = re.search(r"<(\d+)", spec)
        assert lower and upper, spec
        assert int(upper.group(1)) == int(lower.group(1)) + 1, spec
        # 2.0.0 is the first release that sends API version 2026-10-21
        assert int(lower.group(1)) >= 2, spec
