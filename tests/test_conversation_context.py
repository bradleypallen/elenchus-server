"""The model is sent the whole conversation, in both conditions.

Until 0.28.0 the opponent was sent the last six exchanges and, after the
tenth turn, a "rolling summary" ahead of them. The summary was always
made from turns 6 to 10, whatever the length of the conversation; it read
the first 200 characters of each message; each one replaced the last;
and it was recorded nowhere. By turn 21 of a conversation nine turns were
in neither the summary nor the six exchanges; by turn 31, nineteen. The
baseline was sent the last eight exchanges and no summary.

A session's conversation is a small part of what the model reads, so it
is sent whole, alike in both conditions, and there is no summary. What
was sent at a turn is then the stored conversation up to it and the
turn's own row — nothing else to have kept.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re

import pytest

from elenchus import opponent as opponent_module
from elenchus.dialectical_state import DialecticalState
from elenchus.llm_client import ChatCategory, ChatResult
from elenchus.opponent import HISTORY_MAX_MESSAGES, Opponent

TURN = json.dumps({"speech_acts": [], "new_tensions": [], "response": "A reply."})


class _Model:
    """Stands where `Opponent._llm_client` is and keeps what it is sent."""

    def __init__(self):
        self.sent: list[list[dict]] = []

    def _answer(self, messages) -> ChatResult:
        self.sent.append(list(messages))
        return ChatResult(
            category=ChatCategory.SUCCESS,
            text=TURN,
            attempts=1,
            latency_ms=5,
            prompt_tokens=100,
            completion_tokens=20,
            model="m",
        )

    def chat(self, messages, *, system=None, max_tokens=2000, model=None):
        return self._answer(messages)

    async def achat(self, messages, *, system=None, max_tokens=2000, model=None):
        return self._answer(messages)


def _opponent() -> tuple[Opponent, _Model]:
    opponent = Opponent(model="m", api_key="sk-made-up", base_url="http://127.0.0.1:9")
    model = _Model()
    opponent._llm_client = model
    return opponent, model


def _turns_in(messages: list[dict]) -> list[int]:
    return sorted({int(n) for m in messages for n in re.findall(r"\[turn (\d+)\]", m["content"])})


def _talk(state: DialecticalState, turns: int) -> None:
    for turn in range(1, turns + 1):
        state.add_conversation("user", f"[turn {turn}] a claim")
        state.add_conversation("assistant", f"[turn {turn}] a reply")


class TestTheOpponent:
    @pytest.mark.parametrize("before", [0, 1, 7, 10, 20, 30, 60])
    def test_every_earlier_turn_is_sent_word_for_word(self, before):
        opponent, _ = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        _talk(state, before)
        messages, capture = opponent._build_request("a new claim", state, None)
        assert _turns_in(messages[:-1]) == list(range(1, before + 1))
        assert len(messages) == 2 * before + 1
        assert [m["role"] for m in messages[:-1]] == ["user", "assistant"] * before
        assert capture["history_window"] == 2 * before
        assert capture["summary_included"] is False
        assert "RESPONDENT SAYS" in messages[-1]["content"]

    def test_nothing_stands_in_for_the_conversation(self):
        """No summary, and no line the model never wrote: a summary left
        in a dialectic by an earlier release is not sent."""
        opponent, _ = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        _talk(state, 25)
        state.set_summary("A SUMMARY FROM AN EARLIER RELEASE")
        messages, _ = opponent._build_request("a new claim", state, None)
        everything = "\n".join(m["content"] for m in messages)
        assert "SUMMARY" not in everything.replace("RESPONDENT SAYS", "")
        assert "Understood. I have the dialectical context." not in everything

    def test_thirty_turns_through_respond_make_thirty_calls(self):
        """One call a turn — none for a summary at the tenth, the
        twentieth or the thirtieth — and each is sent all that came
        before it."""
        opponent, model = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        for turn in range(1, 31):
            opponent.respond(f"[turn {turn}] a claim", state)
        assert len(model.sent) == 30
        assert [len(sent) for sent in model.sent] == [2 * n + 1 for n in range(30)]
        assert not any("Summarize" in m["content"] for sent in model.sent for m in sent)
        assert state.get_summary() == ""

    def test_the_awaited_path_is_the_same(self):
        opponent, model = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        for turn in range(1, 13):
            asyncio.run(opponent.async_respond(f"[turn {turn}] a claim", state))
        assert [len(sent) for sent in model.sent] == [2 * n + 1 for n in range(12)]

    def test_the_turn_log_says_how_much_was_sent(self):
        opponent, _ = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        for turn in range(1, 16):
            opponent.respond(f"[turn {turn}] a claim", state)
        rows = state.base.con.execute(
            "SELECT history_window, summary_included FROM turn_log ORDER BY id"
        ).fetchall()
        assert rows == [(2 * n, False) for n in range(15)]


class TestTheBaseline:
    def test_every_earlier_turn_is_sent_word_for_word(self):
        opponent, model = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        _talk(state, 30)
        asyncio.run(opponent.async_baseline_respond("what next?", state))
        (sent,) = model.sent
        assert _turns_in(sent[:-1]) == list(range(1, 31))
        assert len(sent) == 61 and sent[-1] == {"role": "user", "content": "what next?"}

    def test_both_conditions_are_sent_the_same_conversation(self):
        """The difference between the conditions is the interlocutor, not
        how much of the conversation each is allowed to remember."""
        opponent, model = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        _talk(state, 18)
        as_opponent = opponent._build_request("a new claim", state, None)[0][:-1]
        asyncio.run(opponent.async_baseline_respond("a new claim", state))
        assert model.sent[0][:-1] == as_opponent


class TestTheCeiling:
    """For a dialectic of a length no session reaches: a hundred exchanges
    in an hour would be one every 36 seconds."""

    def test_it_is_a_hundred_exchanges(self):
        assert HISTORY_MAX_MESSAGES == 200

    def test_at_the_ceiling_everything_is_still_sent(self, caplog):
        opponent, _ = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        _talk(state, 100)
        with caplog.at_level("WARNING", logger="elenchus.opponent"):
            messages, capture = opponent._build_request("a new claim", state, None)
        assert _turns_in(messages[:-1]) == list(range(1, 101))
        assert capture["history_window"] == 200 and not caplog.records

    def test_past_it_the_oldest_are_left_out_and_the_journal_says_so(self, caplog):
        opponent, model = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        _talk(state, 105)
        with caplog.at_level("WARNING", logger="elenchus.opponent"):
            messages, capture = opponent._build_request("a new claim", state, None)
        assert _turns_in(messages[:-1]) == list(range(6, 106))
        assert capture["history_window"] == 200 and messages[0]["role"] == "user"
        assert "210 messages long" in caplog.text and "the last 200" in caplog.text
        asyncio.run(opponent.async_baseline_respond("what next?", state))
        assert _turns_in(model.sent[0][:-1]) == list(range(6, 106))

    def test_what_is_kept_begins_with_the_respondent(self):
        """A conversation of an odd length (there is none today: messages
        are stored in pairs) must not begin with a reply."""
        state = DialecticalState.in_memory("Kinds of tides")
        _talk(state, 100)
        state.add_conversation("user", "[turn 101] a claim with no reply yet")
        kept = Opponent._conversation_for_request(state)
        assert kept[0]["role"] == "user" and len(kept) == 199


class TestTheSummaryIsGone:
    def test_nothing_in_the_opponent_makes_one(self):
        source = inspect.getsource(opponent_module)
        assert "Summarize this Elenchus dialectic" not in source
        assert "SUMMARY OF EARLIER DISCUSSION" not in source
        for name in ("summary_due", "_update_summary", "async_summary", "_summary_prompt"):
            assert not hasattr(Opponent, name), name

    def test_the_report_keeps_its_own(self):
        """The PDF report's analytical summary is another thing: asked for
        by a person, shown to them, never sent back to the model."""
        assert hasattr(Opponent, "generate_summary")
