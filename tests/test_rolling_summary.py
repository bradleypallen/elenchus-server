"""The rolling summary is made after the turn, not inside it.

Every twentieth stored message — every tenth turn — the opponent asks the
model for a short summary of the dialectic. Until 0.27.0 the server made
that call inside the turn's request: on the event loop, under the
dialectic's lock, with the blocking client. The tenth turn waited for it,
and so did every other request to the server (a 4-second summary made an
unrelated health check take 3.95 s); a provider that hung there would
have held everyone for as long as the libraries' ten minutes, several
times over. The server now answers the turn first and makes the summary
afterwards, with the awaitable client and a limit of its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os

import pytest
from fastapi.testclient import TestClient

import elenchus.server as srv
from elenchus import auth
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.dialectical_state import DialecticalState
from elenchus.llm_client import ChatCategory, ChatResult
from elenchus.opponent import SUMMARY_CALL_SECONDS, Opponent

client = TestClient(srv.app)
_test_data_dir = os.environ["ELENCHUS_DATA"]
SUMMARY = "Summarize this Elenchus dialectic"
TURN = json.dumps({"speech_acts": [], "new_tensions": [], "response": "A reply."})


class _Model:
    """Stands where `Opponent._llm_client` is: answers a turn, answers a
    summary, and keeps what it was asked and how."""

    def __init__(self, summary: str | None = "A summary of the dialectic."):
        self.summary = summary
        self.asked: list[dict] = []

    def _answer(self, how: str, messages, max_call_s) -> ChatResult:
        text = messages[-1]["content"]
        is_summary = SUMMARY in text
        self.asked.append({"how": how, "summary": is_summary, "max_call_s": max_call_s})
        if is_summary and self.summary is None:
            return ChatResult(
                category=ChatCategory.TIMEOUT,
                attempts=1,
                latency_ms=20000,
                model="m",
                error_message="Request timed out.",
            )
        return ChatResult(
            category=ChatCategory.SUCCESS,
            text=self.summary if is_summary else TURN,
            attempts=1,
            latency_ms=5,
            prompt_tokens=100,
            completion_tokens=20,
            model="m",
        )

    def chat(self, messages, *, system=None, max_tokens=2000, model=None, max_call_s=None):
        return self._answer("blocking", messages, max_call_s)

    async def achat(self, messages, *, system=None, max_tokens=2000, model=None, max_call_s=None):
        return self._answer("awaited", messages, max_call_s)

    def summaries(self) -> list[dict]:
        return [a for a in self.asked if a["summary"]]


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in ("usage", "auth_sessions", "sessions", "bases", "actors"):
            con.execute(f"DELETE FROM {table}")
    for _name, handle in list(reg._handles.items()):
        with contextlib.suppress(Exception):
            handle.state.base.con.close()
    reg._handles.clear()
    client.cookies.clear()
    _wipe()
    yield
    client.cookies.clear()
    _wipe()


def _wipe():
    for root, _dirs, files in os.walk(_test_data_dir):
        for f in files:
            if f.endswith(".duckdb") and f != "platform.duckdb":
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(root, f))


@pytest.fixture
def model(monkeypatch):
    fake = _Model()
    monkeypatch.setattr(srv.opponent, "_llm_client", fake)
    return fake


def _person_with(name: str = "tides") -> dict:
    con = get_registry().platform_con()
    uid = pdb.create_actor(
        con, kind="user", email="u@example.com", display_name="U", password_hash=None
    )
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(uid))
    assert client.post("/api/dialectics", json={"name": name}).status_code == 200
    return {"id": uid, "kind": "user"}


def _say(name: str, n: int) -> list[int]:
    return [
        client.post(
            f"/api/dialectics/{name}/message", json={"message": f"Claim number {i}."}
        ).status_code
        for i in range(n)
    ]


def _summary_of(name: str) -> str:
    return get_registry().get(name).get_summary()


class TestOnTheServer:
    def test_made_after_the_tenth_turn_with_the_awaitable_client(self, model):
        _person_with()
        assert _say("tides", 9) == [200] * 9
        assert model.summaries() == [] and _summary_of("tides") == ""
        assert _say("tides", 1) == [200]
        # (The test client runs what a route leaves for after the reply
        # before it returns, so the summary is there to look at.)
        assert _summary_of("tides") == "A summary of the dialectic."
        assert model.summaries() == [
            {"how": "awaited", "summary": True, "max_call_s": SUMMARY_CALL_SECONDS}
        ]
        # ... and nothing on this path used the blocking client at all.
        assert {a["how"] for a in model.asked} == {"awaited"}

    def test_it_is_recorded_as_a_rolling_summary(self, model):
        person = _person_with()
        _say("tides", 10)
        rows = (
            get_registry()
            .platform_con()
            .execute(
                "SELECT purpose, count(*) FROM usage WHERE actor_id = ? GROUP BY 1 ORDER BY 1",
                [person["id"]],
            )
            .fetchall()
        )
        assert rows == [("dialectic_turn", 10), ("rolling_summary", 1)]

    def test_a_summary_that_fails_costs_the_turn_nothing(self, monkeypatch, caplog):
        fake = _Model(summary=None)
        monkeypatch.setattr(srv.opponent, "_llm_client", fake)
        _person_with()
        with caplog.at_level("WARNING", logger="elenchus.opponent"):
            assert _say("tides", 10) == [200] * 10
        assert _summary_of("tides") == ""
        assert len(fake.summaries()) == 1
        assert any("Rolling summary not made" in r.getMessage() for r in caplog.records)
        assert _say("tides", 1) == [200]  # and the dialectic goes on

    def test_again_at_the_twentieth_turn(self, model):
        _person_with()
        _say("tides", 20)
        assert len(model.summaries()) == 2

    def test_a_record_closed_meanwhile_is_left_as_it_was(self, model, monkeypatch, caplog):
        """A study text submitted while the summary was being made: the
        archived base is the state at submission."""
        _person_with()
        _say("tides", 9)
        monkeypatch.setattr(srv, "_record_takes_no_more", lambda name: True)
        with caplog.at_level("INFO", logger="elenchus.server"):
            assert _say("tides", 1) == [200]
        assert len(model.summaries()) == 1 and _summary_of("tides") == ""
        assert any("closed meanwhile" in r.getMessage() for r in caplog.records)

    def test_a_dialectic_deleted_meanwhile(self, model, caplog):
        with caplog.at_level("INFO", logger="elenchus.server"):
            asyncio.run(srv._rolling_summary("never-was", {"id": 1}))
        assert model.asked == []
        assert any("deleted meanwhile" in r.getMessage() for r in caplog.records)

    def test_an_ordinary_dialectic_is_not_a_closed_record(self, model):
        _person_with()
        assert srv._record_takes_no_more("tides") is False


class TestWhenAndWhat:
    def test_due_every_twenty_stored_messages(self):
        state = DialecticalState.in_memory("tides")
        assert Opponent.summary_due(state) is False
        for i in range(1, 41):
            state.add_conversation("user" if i % 2 else "assistant", f"Message {i}.")
            assert Opponent.summary_due(state) is (i in (20, 40)), i

    def test_what_the_model_is_asked_is_what_it_always_was(self):
        """Only where and when the call is made changed. This text goes
        to the model in a study session: it is pinned."""
        state = DialecticalState.in_memory("Kinds of tides")
        state.commit("The Moon causes the tides.")
        state.add_conversation("user", "The Moon causes the tides.")
        state.add_conversation("assistant", "Does the Sun play a part?")
        assert Opponent._summary_prompt(state) == (
            "Summarize this Elenchus dialectic concisely (3-5 sentences).\n"
            "Focus on: the main commitments, key tensions that were resolved,\n"
            "any retractions or refinements, and the current trajectory.\n"
            "\n"
            "Topic: Kinds of tides\n"
            "Current commitments: 1\n"
            "Material implications: 0\n"
            "\n"
            "Recent exchanges:\n"
            "user: The Moon causes the tides.\n"
            "assistant: Does the Sun play a part?"
        )


class TestTheCommandLineProgram:
    def test_still_makes_it_inside_the_turn(self):
        """One person, no server: `respond` is the blocking path and the
        summary stays where it was — with the same limit on its call."""
        opponent = Opponent(model="m", api_key="sk-made-up", base_url="http://127.0.0.1:9")
        fake = _Model()
        opponent._llm_client = fake
        state = DialecticalState.in_memory("tides")
        for i in range(10):
            opponent.respond(f"Claim number {i}.", state)
        assert state.get_summary() == "A summary of the dialectic."
        assert fake.summaries() == [
            {"how": "blocking", "summary": True, "max_call_s": SUMMARY_CALL_SECONDS}
        ]
