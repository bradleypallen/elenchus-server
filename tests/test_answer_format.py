"""The shape the opponent's answers are held to (`answer_format.py`).

With structured outputs the provider constrains the model's output to this
schema as it is generated, so an answer in prose only — which records no
claims and no tensions — cannot be produced. The schema is model input in
a study, like the prompt: these tests pin its label and hash, keep it
within the API's rules and in step with what the prompt describes and
what `_apply` reads, and check that it is sent where it should be and
recorded on every turn.
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest

from elenchus import answer_format, prompts, turn_log
from elenchus.dialectical_state import DialecticalState
from elenchus.llm_client import ChatCategory, ChatResult
from elenchus.opponent import Opponent

# Change these only with a new VERSION, docs/prompts.md and the changelog.
PINNED_VERSION = "opponent/2026-12-13"
PINNED_SHA256 = "0eb796d302b970eda7bd52719060095f152fb9d2e40cf74f48a40acfe1e14754"


def _valid(value, schema) -> bool:
    """The subset of JSON Schema the answer format uses, checked as the
    API's constrained decoding would hold an answer to it."""
    if "anyOf" in schema:
        return any(_valid(value, s) for s in schema["anyOf"])
    kind = schema.get("type")
    if "enum" in schema and value not in schema["enum"]:
        return False
    if kind == "null":
        return value is None
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "array":
        return isinstance(value, list) and all(_valid(v, schema["items"]) for v in value)
    if kind == "object":
        if not isinstance(value, dict):
            return False
        if any(k not in value for k in schema.get("required", [])):
            return False
        if schema.get("additionalProperties") is False and set(value) - set(schema["properties"]):
            return False
        return all(_valid(v, schema["properties"][k]) for k, v in value.items())
    raise AssertionError(f"a type the answer format should not use: {kind}")


def _objects(schema):
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            yield schema
        for value in schema.values():
            yield from _objects(value)
    elif isinstance(schema, list):
        for value in schema:
            yield from _objects(value)


class TestPinned:
    def test_label_and_hash(self):
        assert answer_format.VERSION == PINNED_VERSION
        assert answer_format.sha256() == PINNED_SHA256, (
            "The answer format changed. That is model input in a study: give it a new "
            "VERSION, update these pins, docs/prompts.md and the changelog together."
        )

    def test_the_docs_carry_the_label_and_hash(self):
        from pathlib import Path

        page = (Path(__file__).parent.parent / "docs" / "prompts.md").read_text()
        assert PINNED_VERSION in page and PINNED_SHA256 in page


class TestWithinTheApisRules:
    def test_every_object_is_closed(self):
        for obj in _objects(answer_format.SCHEMA):
            assert obj.get("additionalProperties") is False, obj

    def test_no_limits_the_api_does_not_take(self):
        text = json.dumps(answer_format.SCHEMA)
        for word in ("minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems"):
            assert word not in text, word
        assert "$ref" not in text  # nothing recursive


class TestInStepWithThePromptAndTheApplication:
    def test_the_speech_acts_the_prompt_names(self):
        text = prompts.packaged("elenchus").text
        line = re.search(r'\{"type": ((?:"[A-Z_]+"\|?)+)', text).group(1)
        assert set(re.findall(r'"([A-Z_]+)"', line)) == set(answer_format.SPEECH_ACT_TYPES)

    def test_every_field_the_prompt_describes_is_allowed(self):
        act = answer_format.SCHEMA["properties"]["speech_acts"]["items"]["properties"]
        tension = answer_format.SCHEMA["properties"]["new_tensions"]["items"]["properties"]
        assert set(act) == {
            "type",
            "proposition",
            "target_tension_id",
            "old_proposition",
            "source",
        }
        assert set(tension) == {"gamma", "delta", "reason"}

    @pytest.mark.parametrize(
        "answer",
        [
            {"speech_acts": [], "new_tensions": [], "response": "Go on."},
            {
                "speech_acts": [
                    {"type": "COMMIT", "proposition": "Tides follow the moon."},
                    {"type": "DENY", "proposition": "The sun has no part.", "source": "text"},
                    {"type": "ACCEPT_TENSION", "target_tension_id": 2, "proposition": None},
                    {
                        "type": "REFINE",
                        "proposition": "Tides mostly follow the moon.",
                        "old_proposition": "Tides follow the moon.",
                        "source": None,
                        "target_tension_id": None,
                    },
                ],
                "new_tensions": [
                    {"gamma": ["Tides follow the moon."], "delta": ["X."], "reason": "Because."}
                ],
                "response": "Then what of the sun?",
            },
        ],
    )
    def test_answers_the_application_reads_are_answers_the_format_allows(self, answer):
        assert _valid(answer, answer_format.SCHEMA)

    @pytest.mark.parametrize(
        "answer",
        [
            "Just prose.",
            {"response": "Missing the lists."},
            {"speech_acts": [{"type": "ASSERT"}], "new_tensions": [], "response": "."},
            {"speech_acts": [], "new_tensions": [], "response": ".", "aside": "extra"},
            {"speech_acts": [], "new_tensions": [{"gamma": ["a"]}], "response": "."},
        ],
    )
    def test_what_it_rules_out(self, answer):
        assert not _valid(answer, answer_format.SCHEMA)

    def test_an_answer_with_every_optional_field_null_is_applied(self):
        """Constrained decoding may fill an optional field with null; the
        application must read that as absent."""
        state = DialecticalState.in_memory("Kinds of tides")
        opponent = Opponent(model="m", api_key="sk-made-up", base_url="http://127.0.0.1:9")
        opponent._apply(
            {
                "speech_acts": [
                    {
                        "type": "COMMIT",
                        "proposition": "Tides follow the moon.",
                        "target_tension_id": None,
                        "old_proposition": None,
                        "source": None,
                    }
                ],
                "new_tensions": [],
                "response": "Noted.",
            },
            state,
        )
        assert state.to_dict()["commitments"] == ["Tides follow the moon."]


class _Model:
    """Keeps the format each call carried; reports it as a provider on
    the Anthropic protocol would."""

    def __init__(self):
        self.formats: list = []

    def _answer(self, output_schema) -> ChatResult:
        self.formats.append(output_schema)
        text = json.dumps({"speech_acts": [], "new_tensions": [], "response": "Go on."})
        return ChatResult(
            category=ChatCategory.SUCCESS,
            text=text,
            attempts=1,
            latency_ms=5,
            prompt_tokens=10,
            completion_tokens=5,
            model="m",
            constrained=output_schema is not None,
            stop_reason="end_turn",
        )

    def chat(self, messages, *, system=None, max_tokens=2000, model=None, output_schema=None):
        return self._answer(output_schema)

    async def achat(
        self, messages, *, system=None, max_tokens=2000, model=None, output_schema=None
    ):
        return self._answer(output_schema)


def _opponent(**kw) -> tuple[Opponent, _Model]:
    opponent = Opponent(model="m", api_key="sk-made-up", base_url="http://127.0.0.1:9", **kw)
    model = _Model()
    opponent._llm_client = model
    return opponent, model


class TestWhereItIsSent:
    def test_every_opponent_turn_both_paths(self):
        opponent, model = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        opponent.respond("A claim.", state)
        asyncio.run(opponent.async_respond("Another.", state))
        assert model.formats == [answer_format.SCHEMA, answer_format.SCHEMA]

    def test_not_the_baseline_the_summary_or_the_model_check(self):
        opponent, model = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        asyncio.run(opponent.async_baseline_respond("Help me write.", state))
        opponent.generate_summary(state)
        asyncio.run(opponent.async_which_model())
        assert model.formats == [None, None, None]

    def test_not_with_the_phase_b_acts_on(self):
        opponent, model = _opponent(enable_phase_b=True)
        opponent.respond("A claim.", DialecticalState.in_memory("Kinds of tides"))
        assert model.formats == [None]


class TestRecordedOnEveryTurn:
    def test_the_label_and_why_the_reply_ended(self):
        opponent, _ = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        opponent.respond("A claim.", state)
        (turn,) = turn_log.list_turns(state.base.con)
        assert (turn["output_schema"], turn["stop_reason"]) == (PINNED_VERSION, "end_turn")

    def test_none_when_the_provider_was_not_sent_one(self):
        opponent, model = _opponent()
        state = DialecticalState.in_memory("Kinds of tides")
        asyncio.run(opponent.async_baseline_respond("Help me write.", state))
        (turn,) = turn_log.list_turns(state.base.con)
        assert turn["output_schema"] is None and turn["stop_reason"] == "end_turn"
