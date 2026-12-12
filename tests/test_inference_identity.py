"""Every inference call carries its identity — the model the provider
reports, its request id, the sampling parameters sent — from the client,
through the turn log and the usage table, into the export.

This is the study's model-stability protocol: a participant whose two
sessions ran on different model versions ("a straddled pair") can only be
found from what the provider *returned*, and the parameters can only be
checked if they were written down per call.

The temperature is written down as what was *sent*. Anthropic's API takes
none (API version 2026-10-21 refuses a request that carries one, even at
the default), so on that protocol nothing is sent and NULL is recorded:
the provider's default. An OpenAI-compatible provider gets the one an
operator configured, and only then.
"""

from __future__ import annotations

import asyncio
import contextlib
from unittest.mock import MagicMock, patch

import pytest

import elenchus.server as srv
from elenchus import auth, turn_log
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.dialectical_state import DialecticalState
from elenchus.llm_client import ChatCategory, ChatResult, LLMClient, sendable_temperature
from elenchus.opponent import TEMPERATURE_ENV, Opponent, _env_temperature
from elenchus.server import app  # noqa: F401 — importing the server initialises the registry


def _response(text="ok", *, model="claude-opus-4-8-20260301", rid="msg_01ABC"):
    block = MagicMock()
    block.text = text
    resp = MagicMock()
    resp.content = [block]
    resp.usage = MagicMock(input_tokens=10, output_tokens=5)
    resp.model = model
    resp.id = rid
    return resp


def _client(responses):
    client = MagicMock()
    client.messages.create.side_effect = responses
    return client


class TestClient:
    def test_the_identity_and_parameters_ride_on_the_result(self):
        client = _client([_response()])
        llm = LLMClient(protocol="anthropic", model="claude-opus-4-8", sync_client=client)
        result = llm.chat([{"role": "user", "content": "hi"}], max_tokens=1234)
        assert result.ok
        assert result.model == "claude-opus-4-8"  # what was asked for
        assert result.response_model == "claude-opus-4-8-20260301"  # what answered
        assert result.request_id == "msg_01ABC"
        assert result.temperature is None and result.max_tokens == 1234

    @pytest.mark.parametrize("asked", [None, 1.0, 0.3])
    def test_no_sampling_parameter_goes_to_anthropic(self, asked):
        """Whatever the caller asked for: the API refuses a request that
        carries one, so none is sent and none is recorded as sent."""
        client = _client([_response()])
        llm = LLMClient(protocol="anthropic", model="m", sync_client=client, temperature=asked)
        result = llm.chat([{"role": "user", "content": "hi"}])
        sent = client.messages.create.call_args.kwargs
        assert not {"temperature", "top_p", "top_k"} & set(sent)
        assert llm.temperature is None and result.temperature is None

    def test_an_openai_compatible_provider_gets_the_one_configured(self):
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = "ok"
        resp.usage = MagicMock(prompt_tokens=1, completion_tokens=1)
        resp.model, resp.id = "gpt-x-2026", "chatcmpl-1"
        client = MagicMock()
        client.chat.completions.create.side_effect = [resp]
        llm = LLMClient(protocol="openai", model="gpt-x", sync_client=client, temperature=0.3)
        result = llm.chat([{"role": "user", "content": "hi"}])
        assert client.chat.completions.create.call_args.kwargs["temperature"] == 0.3
        assert result.temperature == 0.3

    def test_which_protocol_takes_one(self):
        assert sendable_temperature("anthropic", 0.3) is None
        assert sendable_temperature("anthropic", None) is None
        assert sendable_temperature("openai", 0.3) == 0.3
        assert sendable_temperature("openai", None) is None

    def test_openai_shape(self):
        choice = MagicMock()
        choice.message.content = "ok"
        resp = MagicMock()
        resp.choices = [choice]
        resp.usage = MagicMock(prompt_tokens=10, completion_tokens=5)
        resp.model = "gpt-x-2026"
        resp.id = "chatcmpl-9"
        client = MagicMock()
        client.chat.completions.create.side_effect = [resp]
        result = LLMClient(protocol="openai", model="gpt-x", sync_client=client).chat(
            [{"role": "user", "content": "hi"}]
        )
        assert (result.response_model, result.request_id) == ("gpt-x-2026", "chatcmpl-9")
        # nothing configured, nothing sent: the provider's own default
        assert "temperature" not in client.chat.completions.create.call_args.kwargs
        assert result.temperature is None

    def test_a_response_without_identity_is_recorded_as_unknown(self):
        resp = _response()
        del resp.model  # MagicMock would otherwise answer with a mock
        resp.id = 12345  # not a string
        client = _client([resp])
        result = LLMClient(protocol="anthropic", model="m", sync_client=client).chat(
            [{"role": "user", "content": "hi"}]
        )
        assert result.ok and result.response_model == "" and result.request_id == ""

    def test_a_failed_call_still_records_what_was_sent(self):
        client = _client([RuntimeError("boom")])
        llm = LLMClient(protocol="anthropic", model="m", sync_client=client, max_attempts=1)
        result = llm.chat([{"role": "user", "content": "hi"}], max_tokens=99)
        assert not result.ok
        assert result.temperature is None and result.max_tokens == 99
        assert result.response_model == "" and result.request_id == ""

    def test_the_async_path_matches(self):
        async def create(**kwargs):
            return _response()

        client = MagicMock()
        client.messages.create = create
        llm = LLMClient(protocol="anthropic", model="m", async_client=client)
        result = asyncio.run(llm.achat([{"role": "user", "content": "hi"}]))
        assert result.response_model == "claude-opus-4-8-20260301"
        assert result.request_id == "msg_01ABC" and result.temperature is None


class TestEnvironment:
    def test_nothing_is_configured_by_default(self, monkeypatch):
        monkeypatch.delenv(TEMPERATURE_ENV, raising=False)
        assert _env_temperature() is None
        opp = Opponent(api_key=None)
        assert opp.configured_temperature is None and opp.temperature is None
        assert opp.temperature_problem() is None

    def test_a_configured_value_cannot_reach_anthropic_and_says_so(self, monkeypatch):
        monkeypatch.setenv(TEMPERATURE_ENV, "0.2")
        assert _env_temperature() == 0.2
        opp = Opponent(api_key=None)
        assert opp.configured_temperature == 0.2
        assert opp.temperature is None and opp._llm_client.temperature is None
        problem = opp.temperature_problem()
        assert TEMPERATURE_ENV in problem and "0.2" in problem and problem.endswith(".")

    def test_the_providers_own_default_is_not_a_problem(self, monkeypatch):
        """`ELENCHUS_TEMPERATURE=1.0` was the documented setting: it asks
        for what happens anyway."""
        monkeypatch.setenv(TEMPERATURE_ENV, "1.0")
        opp = Opponent(api_key=None)
        assert opp.temperature is None and opp.temperature_problem() is None

    def test_an_openai_compatible_provider_takes_it(self, monkeypatch):
        monkeypatch.setenv(TEMPERATURE_ENV, "0.2")
        opp = Opponent(api_key="test-key", protocol="openai")
        assert opp.temperature == 0.2 and opp._llm_client.temperature == 0.2
        assert opp.temperature_problem() is None
        assert Opponent(api_key="test-key", protocol="openai", temperature=0.7).temperature == 0.7

    def test_a_change_of_protocol_changes_what_is_sent(self, monkeypatch):
        monkeypatch.delenv(TEMPERATURE_ENV, raising=False)
        opp = Opponent(api_key="test-key", temperature=0.4)
        assert opp.temperature is None and opp.temperature_problem() is not None
        opp.reconfigure(protocol="openai")
        assert opp.temperature == 0.4 and opp._llm_client.temperature == 0.4
        assert opp.temperature_problem() is None
        opp.reconfigure(protocol="anthropic")
        assert opp.temperature is None and opp._llm_client.temperature is None

    @pytest.mark.parametrize("bad", ["", "warm", "-1", "2.5", "nan"])
    def test_nonsense_means_nothing_is_configured(self, monkeypatch, caplog, bad):
        monkeypatch.setenv(TEMPERATURE_ENV, bad)
        assert _env_temperature() is None


class TestStartupCheck:
    """`server._check_temperature`, run at startup and after a change of
    the LLM settings: a configured temperature that is not in force must
    not pass without a word."""

    def _alerts(self, monkeypatch):
        from elenchus import alerting

        seen = []
        monkeypatch.setattr(alerting, "dispatch", lambda alert: seen.append(alert) or True)
        return seen

    def test_nothing_configured_is_logged_and_passes(self, monkeypatch, caplog):
        seen = self._alerts(monkeypatch)
        monkeypatch.setattr(srv.opponent, "configured_temperature", None)
        monkeypatch.setattr(srv.opponent, "protocol", "anthropic")
        with caplog.at_level("INFO", logger="elenchus.server"):
            assert srv._check_temperature() is True
        assert "not sent (provider default)" in caplog.records[-1].getMessage()
        assert seen == []

    def test_one_that_cannot_be_sent_is_an_error_and_an_alert(self, monkeypatch, caplog):
        from elenchus import alerting

        seen = self._alerts(monkeypatch)
        monkeypatch.setattr(srv.opponent, "configured_temperature", 0.2)
        monkeypatch.setattr(srv.opponent, "protocol", "anthropic")
        with caplog.at_level("ERROR", logger="elenchus.server"):
            assert srv._check_temperature() is False
        assert [r.levelname for r in caplog.records] == ["ERROR"]
        assert TEMPERATURE_ENV in caplog.records[0].getMessage()
        assert [a.category for a in seen] == ["temperature.not_settable"]
        assert seen[0].severity is alerting.Severity.HIGH

    def test_one_that_is_sent_passes(self, monkeypatch, caplog):
        seen = self._alerts(monkeypatch)
        monkeypatch.setattr(srv.opponent, "configured_temperature", 0.2)
        monkeypatch.setattr(srv.opponent, "protocol", "openai")
        with caplog.at_level("INFO", logger="elenchus.server"):
            assert srv._check_temperature() is True
        assert "0.2 (sent)" in caplog.records[-1].getMessage()
        assert seen == []

    def test_a_failing_alert_channel_cannot_stop_startup(self, monkeypatch):
        from elenchus import alerting

        def boom(alert):
            raise RuntimeError("no channel")

        monkeypatch.setattr(alerting, "dispatch", boom)
        monkeypatch.setattr(srv.opponent, "configured_temperature", 0.2)
        monkeypatch.setattr(srv.opponent, "protocol", "anthropic")
        assert srv._check_temperature() is False

    def test_the_provider_libraries_are_named(self, caplog):
        libs = srv._provider_libraries()
        assert set(libs) == {"anthropic", "openai"} and all(libs.values())
        with caplog.at_level("INFO", logger="elenchus.server"):
            srv._log_provider_libraries()
        assert libs["anthropic"] in caplog.records[-1].getMessage()


class TestTurnLog:
    def test_the_columns_are_written(self):
        state = DialecticalState.in_memory("t")
        result = ChatResult(
            category=ChatCategory.SUCCESS,
            text="{}",
            attempts=1,
            latency_ms=3,
            prompt_tokens=1,
            completion_tokens=1,
            model="claude-opus-4-8",
            response_model="claude-opus-4-8-20260301",
            request_id="msg_9",
            temperature=0.5,
            max_tokens=2000,
        )
        turn_log.record_turn(
            state.base.con, mode="elenchus", user_message="hi", chat_result=result
        )
        (row,) = turn_log.list_turns(state.base.con)
        assert row["model"] == "claude-opus-4-8"
        assert row["response_model"] == "claude-opus-4-8-20260301"
        assert row["request_id"] == "msg_9"
        assert row["temperature"] == 0.5 and row["max_tokens"] == 2000
        state.base.con.close()

    def test_absent_identity_is_null_not_empty(self):
        state = DialecticalState.in_memory("t")
        turn_log.record_turn(
            state.base.con,
            mode="elenchus",
            user_message="hi",
            chat_result=ChatResult(category=ChatCategory.SUCCESS, text="{}", model="m"),
        )
        (row,) = turn_log.list_turns(state.base.con)
        assert row["response_model"] is None and row["request_id"] is None
        state.base.con.close()


@pytest.fixture
def _platform():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in ("usage", "auth_sessions", "actors"):
            con.execute(f"DELETE FROM {table}")
    for _name, handle in list(reg._handles.items()):
        with contextlib.suppress(Exception):
            handle.state.base.con.close()
    reg._handles.clear()
    yield con


class TestUsage:
    def test_record_usage_stores_the_identity(self, _platform):
        con = _platform
        pdb.record_usage(
            con,
            actor_id=None,
            base_id=None,
            model="claude-opus-4-8",
            category="success",
            prompt_tokens=1,
            completion_tokens=1,
            cost_usd=0.0,
            attempts=1,
            latency_ms=1,
            response_model="claude-opus-4-8-20260301",
            request_id="msg_1",
        )
        assert con.execute("SELECT response_model, request_id FROM usage").fetchone() == (
            "claude-opus-4-8-20260301",
            "msg_1",
        )

    def test_the_recorder_passes_it_through(self, _platform):
        """A real turn: the client's result reaches the usage row."""
        con = _platform
        actor_id = pdb.create_actor(
            con,
            kind="user",
            email="u@example.com",
            display_name="u",
            password_hash=auth.hash_password("pw"),
        )
        state = DialecticalState.in_memory("t")
        opp = Opponent(api_key=None, model="claude-opus-4-8")
        reply = ChatResult(
            category=ChatCategory.SUCCESS,
            text='{"speech_acts":[],"new_tensions":[],"response":"ok"}',
            attempts=1,
            latency_ms=5,
            prompt_tokens=10,
            completion_tokens=5,
            model="claude-opus-4-8",
            response_model="claude-opus-4-8-20260301",
            request_id="msg_2",
        )
        with patch.object(opp._llm_client, "chat", return_value=reply):
            opp.respond("hi", state, actor_id=actor_id, base_id="b")
        assert con.execute("SELECT response_model, request_id FROM usage").fetchone() == (
            "claude-opus-4-8-20260301",
            "msg_2",
        )
        state.base.con.close()
