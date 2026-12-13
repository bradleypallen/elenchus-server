"""The "applied via the UI" note, and only when a button sent the message.

The accept, contest and retract buttons change the state first and then
post a follow-up message with a `context` naming what they did; the
opponent is told, in a note on that turn, that the state already
reflects it (`Opponent._ui_action_note`). Until 0.30.0 the note was added
to any message *beginning* with the buttons' wording, so a respondent who
typed "I accept tension T1." was told the act had been applied when
nothing had — and under `elenchus/2026-12-13` an act in words is the
opponent's to record. These pin both halves: no context, no note; a
button's context, the note exactly as it has always read.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from elenchus.dialectical_state import DialecticalState
from elenchus.opponent import Opponent

INDEX = Path(__file__).resolve().parents[1] / "src" / "elenchus" / "static" / "index.html"
NOTE = "[NOTE: This action was applied via the UI"
GAMMA, DELTA = ["Tides follow the moon."], ["The sun plays no part."]


@pytest.fixture
def state(tmp_path):
    s = DialecticalState.create(str(tmp_path / "b.duckdb"), "Tides")
    s.commit(GAMMA[0])
    s.add_tension(GAMMA, DELTA, "why")
    yield s
    s.base.con.close()


def _last_user_content(state, message, context):
    opp = Opponent(model="m", api_key="sk-made-up", base_url="http://127.0.0.1:9")
    messages, capture = opp._build_request(message, state, context)
    assert capture["request_content"] == messages[-1]["content"]
    return messages[-1]["content"]


class TestTypedWords:
    @pytest.mark.parametrize(
        "message",
        ["I accept tension T1.", "I contest tension T1.", 'I retract: "Tides follow the moon.".'],
    )
    def test_the_buttons_wording_typed_earns_no_note(self, state, message):
        assert NOTE not in _last_user_content(state, message, None)

    def test_a_context_that_names_no_button_earns_no_note(self, state):
        assert NOTE not in _last_user_content(state, "I deny that.", {"action": "none"})
        assert NOTE not in _last_user_content(state, "I accept tension T1.", {})


class TestButtons:
    def test_accept(self, state):
        ctx = {"action": "accept", "tension_id": 1, "gamma": GAMMA, "delta": DELTA}
        content = _last_user_content(state, "I accept tension T1.", ctx)
        assert (
            "[NOTE: This action was applied via the UI — the state above already reflects it. "
            'The tension was T1: {"Tides follow the moon."} |~ {"The sun plays no part."}. '
            "It is now a material implication. This is the respondent's JUST-MADE decision. "
            'Do NOT say it was "already done" or "already processed." Respond as if they just '
            "told you their decision in conversation. Discuss the philosophical implications. "
            "Use the correct tension ID (T1) when referring to it.]"
        ) in content

    def test_contest(self, state):
        ctx = {"action": "contest", "tension_id": 1, "gamma": GAMMA, "delta": DELTA}
        content = _last_user_content(state, "I contest tension T1.", ctx)
        assert (
            'already reflects it. The tension was T1: {"Tides follow the moon."} |~ '
            '{"The sun plays no part."}. This is the respondent\'s JUST-MADE decision.'
        ) in content
        assert "It is now a material implication" not in content

    def test_retract(self, state):
        ctx = {"action": "retract", "proposition": GAMMA[0]}
        content = _last_user_content(state, 'I retract: "Tides follow the moon.".', ctx)
        assert (
            "[NOTE: This action was applied via the UI — the state above already reflects it. "
            "This is the respondent's JUST-MADE decision."
        ) in content
        assert "The tension was" not in content and "Use the correct tension ID" not in content


class TestThePageSendsTheContext:
    def test_every_button_follow_up_names_its_action(self):
        src = INDEX.read_text(encoding="utf-8")
        assert "context: { action: 'accept', tension_id: t.id" in src
        assert "context: { action: 'contest', tension_id: t.id" in src
        assert "context: { action: 'retract', proposition: prop }" in src
        assert set(Opponent.UI_ACTIONS) == {"accept", "contest", "retract"}
