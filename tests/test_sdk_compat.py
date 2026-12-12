"""The provider libraries installed must accept what the application sends.

Every other test puts a stand-in where the provider's client would be, so
a library release that drops a parameter passes the whole suite and then
fails every real call. That happened: from version 1.0 the Anthropic
library's `messages.create` takes no `temperature`, the application sends
one on every call, and a fresh install — which took the newest library —
could not get a single reply from the model. `pyproject.toml` now keeps
that library below 1.0; these tests fail, naming the parameter, if an
installed library stops accepting any argument the application builds.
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

from elenchus.llm_client import DEFAULT_TEMPERATURE, _ProviderAdapter

MESSAGES = [{"role": "user", "content": "Reply with the single word: ok"}]


def _sent(protocol: str) -> dict:
    """The arguments of a call as the application builds them."""
    return _ProviderAdapter(protocol=protocol).build_kwargs(
        model="a-model",
        messages=MESSAGES,
        system="A system prompt.",
        max_tokens=8,
        temperature=DEFAULT_TEMPERATURE,
    )


def _refused(method, kwargs: dict) -> list[str]:
    """The arguments `method` has no parameter for."""
    params = inspect.signature(method).parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return []
    return sorted(k for k in kwargs if k not in params)


class TestWhatWeSendIsAccepted:
    def test_a_temperature_is_sent_on_every_call(self):
        """The premise: if this ever stops being true, the cap on the
        Anthropic library has lost its reason."""
        assert DEFAULT_TEMPERATURE is not None
        assert "temperature" in _sent("anthropic") and "temperature" in _sent("openai")

    @pytest.mark.parametrize("method", [Messages.create, AsyncMessages.create])
    def test_the_anthropic_library(self, method):
        refused = _refused(method, _sent("anthropic"))
        assert not refused, (
            f"anthropic {anthropic.__version__} has no parameter for {refused}: every call "
            "to the model would fail. Keep the library at a version that accepts them "
            "(pyproject.toml), or change what the application sends."
        )

    @pytest.mark.parametrize("method", [Completions.create, AsyncCompletions.create])
    def test_the_openai_library(self, method):
        refused = _refused(method, _sent("openai"))
        assert not refused, (
            f"openai {openai.__version__} has no parameter for {refused}: every call "
            "through an OpenAI-compatible provider would fail."
        )


class TestTheCap:
    def test_the_anthropic_library_is_kept_below_one(self):
        """A fresh install takes the newest library the project allows, so
        the allowance itself is what protects it."""
        pyproject = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
        spec = re.search(r'"anthropic([^"]*)"', pyproject).group(1)
        assert "<1" in spec.replace(" ", ""), spec
        assert int(anthropic.__version__.split(".")[0]) < 1
