"""The model is sent the whole conversation, in both conditions.

Until 0.28.0 the opponent was sent the last six exchanges and, after the
tenth turn, a "rolling summary" ahead of them. The summary was always
made from turns 6 to 10, whatever the length of the conversation; it read
the first 200 characters of each message; each one replaced the last;
and it was recorded nowhere. By turn 21 of a conversation nine turns were
in neither the summary nor the six exchanges; by turn 31, nineteen. The
baseline was sent the last eight exchanges and no summary.

A session's conversation is a small part of what the model reads, so it
is sent whole, alike in both conditions, and there is no summary.

From 0.29.0 the opponent's own earlier replies are sent as it wrote them
(its structured answers, from the turn log), not as the prose the
respondent was shown: shown only the prose, it answered in prose, and
those turns recorded nothing. What was sent at a turn is then the stored
conversation up to it, the earlier turns' rows and the turn's own —
`turn_log.messages_sent` rebuilds it, and the tests below hold it to what
was sent.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re

import pytest

from elenchus import opponent as opponent_module
from elenchus import turn_log
from elenchus.dialectical_state import DialecticalState
from elenchus.llm_client import ChatCategory, ChatResult
from elenchus.opponent import HISTORY_MAX_MESSAGES, Opponent

TURN = json.dumps({"speech_acts": [], "new_tensions": [], "response": "A reply."})


class _Model:
    """Stands where `Opponent._llm_client` is and keeps what it is sent.
    `answers`, when given, is what it says, in turn; else always `TURN`."""

    def __init__(self, answers: list[str] | None = None):
        self.sent: list[list[dict]] = []
        self.answers = list(answers) if answers else None

    def _answer(self, messages) -> ChatResult:
        self.sent.append(list(messages))
        return ChatResult(
            category=ChatCategory.SUCCESS,
            text=self.answers.pop(0) if self.answers else TURN,
            attempts=1,
            latency_ms=5,
            prompt_tokens=100,
            completion_tokens=20,
            model="m",
        )

    def chat(self, messages, *, system=None, max_tokens=2000, model=None, output_schema=None):
        return self._answer(messages)

    async def achat(
        self, messages, *, system=None, max_tokens=2000, model=None, output_schema=None
    ):
        return self._answer(messages)


def _opponent(answers: list[str] | None = None) -> tuple[Opponent, _Model]:
    opponent = Opponent(model="m", api_key="sk-made-up", base_url="http://127.0.0.1:9")
    model = _Model(answers)
    opponent._llm_client = model
    return opponent, model


def _structured(n: int) -> str:
    """A structured answer whose prose differs from what was written."""
    return json.dumps(
        {
            "speech_acts": [{"type": "COMMIT", "proposition": f"Claim {n} holds"}],
            "new_tensions": [],
            "response": f"[reply {n}] in prose",
        }
    )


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
        how much of the conversation each is allowed to remember. (Each
        is sent its own replies as it wrote them — the opponent's are
        structured — so the messages differ only there; these replies
        have no turn-log row, and are sent as stored to both.)"""
        opponent, model = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        _talk(state, 18)
        as_opponent = opponent._build_request("a new claim", state, None)[0][:-1]
        asyncio.run(opponent.async_baseline_respond("a new claim", state))
        assert model.sent[0][:-1] == as_opponent


class TestTheOpponentsOwnReplies:
    """Sent as it wrote them, not as the respondent was shown them."""

    def test_they_are_sent_as_it_wrote_them(self):
        answers = [_structured(n) for n in range(1, 5)]
        opponent, model = _opponent(answers)
        state = DialecticalState.in_memory("Kinds of tides")
        for turn in range(1, 5):
            opponent.respond(f"[turn {turn}] a claim", state)
        last = model.sent[-1]
        assert [m["content"] for m in last[:-1] if m["role"] == "assistant"] == answers[:3]
        assert [m["content"] for m in last[:-1] if m["role"] == "user"] == [
            f"[turn {n}] a claim" for n in range(1, 4)
        ]

    def test_the_respondent_still_reads_the_prose(self):
        """Nothing changes in what is stored for the transcript, the
        page, the report: the prose."""
        opponent, _ = _opponent([_structured(n) for n in range(1, 4)])
        state = DialecticalState.in_memory("Kinds of tides")
        for turn in range(1, 4):
            opponent.respond(f"[turn {turn}] a claim", state)
        replies = [m["content"] for m in state.get_conversation() if m["role"] == "assistant"]
        assert replies == [f"[reply {n}] in prose" for n in range(1, 4)]

    def test_what_it_wrote_is_sent_whatever_it_was(self):
        """A reply with words around the structure, and one in prose with
        no structure at all, go back exactly as written."""
        mixed = "Of course.\n" + _structured(1) + "\nMore to say."
        prose = "Just prose, no structure."
        opponent, model = _opponent([mixed, prose, _structured(3)])
        state = DialecticalState.in_memory("Kinds of tides")
        for turn in range(1, 4):
            opponent.respond(f"[turn {turn}] a claim", state)
        strategies = [t["parse_strategy"] for t in turn_log.list_turns(state.base.con)]
        assert strategies == ["brace_walk", "plain_text_fallback", "direct"]
        assert [m["content"] for m in model.sent[-1] if m["role"] == "assistant"] == [mixed, prose]

    def test_a_reply_with_no_record_is_sent_as_stored(self):
        """A reply stored before the turn log existed (base migration 0003)
        has nothing else to send."""
        opponent, model = _opponent([_structured(4), _structured(5)])
        state = DialecticalState.in_memory("Kinds of tides")
        _talk(state, 3)
        opponent.respond("[turn 4] a claim", state)
        opponent.respond("[turn 5] a claim", state)
        replies = [m["content"] for m in model.sent[-1] if m["role"] == "assistant"]
        assert replies == [f"[turn {n}] a reply" for n in (1, 2, 3)] + [_structured(4)]

    def test_the_turn_log_says_how_many(self):
        opponent, _ = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        _talk(state, 2)
        for turn in range(3, 9):
            opponent.respond(f"[turn {turn}] a claim", state)
        rows = state.base.con.execute(
            "SELECT history_window, history_as_written FROM turn_log ORDER BY id"
        ).fetchall()
        assert rows == [(2 * n, n - 2) for n in range(2, 8)]

    def test_the_awaited_path_is_the_same(self):
        answers = [_structured(n) for n in range(1, 4)]
        opponent, model = _opponent(answers)
        state = DialecticalState.in_memory("Kinds of tides")
        for turn in range(1, 4):
            asyncio.run(opponent.async_respond(f"[turn {turn}] a claim", state))
        assert [m["content"] for m in model.sent[-1] if m["role"] == "assistant"] == answers[:2]

    def test_a_failed_turn_leaves_nothing_behind_to_send(self):
        class _Fails(_Model):
            def _answer(self, messages):
                self.sent.append(list(messages))
                return ChatResult(
                    category=ChatCategory.NETWORK_ERROR, error_message="down", attempts=1
                )

        opponent, _ = _opponent([_structured(1), _structured(3)])
        state = DialecticalState.in_memory("Kinds of tides")
        opponent.respond("[turn 1] a claim", state)
        working = opponent._llm_client
        opponent._llm_client = _Fails()
        with pytest.raises(opponent_module.LLMCallError):
            opponent.respond("[turn 2] a claim", state)
        opponent._llm_client = working
        opponent.respond("[turn 3] a claim", state)
        sent = working.sent[-1]
        assert [m["content"] for m in sent if m["role"] == "assistant"] == [_structured(1)]
        assert len(sent) == 3

    def test_the_baseline_is_sent_what_it_was_sent_before(self):
        """Its replies are stored as written; the column stays empty."""
        opponent, model = _opponent(["First answer.", "Second answer.", "Third."])
        state = DialecticalState.in_memory("Kinds of tides")
        for turn in range(1, 4):
            asyncio.run(opponent.async_baseline_respond(f"[turn {turn}] a question", state))
        assert model.sent[-1][:-1] == state.get_conversation()[:4]
        rows = state.base.con.execute("SELECT history_as_written FROM turn_log").fetchall()
        assert rows == [(None,)] * 3


class TestRebuildingATurn:
    """`turn_log.messages_sent` gives back what a turn sent the model,
    from the records alone."""

    def _session(self) -> tuple[DialecticalState, _Model]:
        answers = [
            _structured(3),
            "Of course.\n" + _structured(4) + "\nMore.",
            "Just prose, no structure.",
            *[_structured(n) for n in range(6, 11)],
        ]
        opponent, model = _opponent(answers)
        state = DialecticalState.in_memory("Kinds of tides")
        _talk(state, 2)  # replies with no turn-log row
        for turn in range(3, 11):
            if turn == 7:
                state.commit(f"A claim made with a button before turn {turn}")
            opponent.respond(f"[turn {turn}] a claim", state)
        return state, model

    def test_every_turn_is_rebuilt_as_it_was_sent(self):
        state, model = self._session()
        ids = [t["id"] for t in turn_log.list_turns(state.base.con)]
        assert len(ids) == len(model.sent) == 8
        for turn_id, sent in zip(ids, model.sent, strict=True):
            assert turn_log.messages_sent(state.base.con, turn_id) == sent

    def test_the_baseline_is_rebuilt_too(self):
        opponent, model = _opponent(["One.", "Two.", "Three."])
        state = DialecticalState.in_memory("Kinds of tides")
        for turn in range(1, 4):
            asyncio.run(
                opponent.async_baseline_respond(
                    f"[turn {turn}] a question", state, draft=f"Draft {turn}."
                )
            )
        ids = [t["id"] for t in turn_log.list_turns(state.base.con)]
        for turn_id, sent in zip(ids, model.sent, strict=True):
            assert turn_log.messages_sent(state.base.con, turn_id) == sent

    def test_past_the_ceiling(self):
        opponent, model = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        _talk(state, 104)
        opponent.respond("[turn 105] a claim", state)
        opponent.respond("[turn 106] a claim", state)
        ids = [t["id"] for t in turn_log.list_turns(state.base.con)]
        for turn_id, sent in zip(ids, model.sent, strict=True):
            assert turn_log.messages_sent(state.base.con, turn_id) == sent

    def test_a_turn_from_before_this_release_is_rebuilt_from_the_prose(self):
        """A turn recorded before 0.29.0 has no count, and was sent the
        stored prose."""
        state, _ = self._session()
        con = state.base.con
        last = turn_log.list_turns(con)[-1]["id"]
        con.execute("UPDATE turn_log SET history_as_written = NULL WHERE id = ?", [last])
        rebuilt = turn_log.messages_sent(con, last)
        assert rebuilt[:-1] == state.get_conversation()[:-2]

    def test_what_cannot_be_rebuilt_says_so(self):
        """A failed call, and a turn sent a rolling summary that was not
        kept (before 0.28.0)."""
        state, _ = self._session()
        con = state.base.con
        failed = turn_log.record_turn(
            con, mode="elenchus", outcome="llm_error", user_message="lost", history_window=20
        )
        assert turn_log.messages_sent(con, failed) is None
        summarised = turn_log.list_turns(con)[-1]["id"]
        con.execute("UPDATE turn_log SET summary_included = true WHERE id = ?", [summarised])
        assert turn_log.messages_sent(con, summarised) is None
        with pytest.raises(LookupError):
            turn_log.messages_sent(con, 10_000)

    def test_a_rebuild_that_does_not_match_its_row_is_refused(self):
        state, _ = self._session()
        con = state.base.con
        last = turn_log.list_turns(con)[-1]["id"]
        con.execute(
            "UPDATE turn_log SET history_as_written = history_as_written + 1 WHERE id = ?",
            [last],
        )
        with pytest.raises(ValueError, match="as written"):
            turn_log.messages_sent(con, last)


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
