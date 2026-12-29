"""The working screen can be read and operated in the default (light) theme.

A walk-through on 2026-12-29 found labels at 1.3:1 to 2.4:1 against the
light background, and Accept / Contest as two unlabelled 8-pixel symbols."""

import re
from pathlib import Path

from elenchus.dialectical_state import DialecticalState

INDEX = Path(__file__).parent.parent / "src" / "elenchus" / "static" / "index.html"


def _source() -> str:
    return INDEX.read_text(encoding="utf-8")


def _luminance(colour: str) -> float:
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    parts = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _tint(colour: str, page: str, alpha: float) -> str:
    return "#" + "".join(
        f"{round(int(colour[i : i + 2], 16) * alpha + int(page[i : i + 2], 16) * (1 - alpha)):02x}"
        for i in (1, 3, 5)
    )


def _light(src: str) -> dict:
    block = src[src.index("  light: {") : src.index("// High contrast (issue #45)")]
    return dict(re.findall(r"'(--[a-z0-9-]+)': '(#[0-9a-f]{6})'", block))


def test_light_theme_accents_are_readable_on_the_page_and_on_their_own_tint():
    src = _source()
    block = src[src.index("const LIGHT_COLORS = {") : src.index("const THEMES = {")]
    accents = dict(re.findall(r"(\w+): '(#[0-9a-f]{6})'", block))
    assert set(accents) == {"commit", "deny", "tension", "imp", "opp"}
    page = _light(src)["--bg"]
    for name, colour in accents.items():
        assert _contrast(colour, page) >= 4.5, name
        assert _contrast(colour, _tint(colour, page, 0.12)) >= 4.5, name


def test_light_theme_muted_text_is_readable_and_set_the_same_in_both_places():
    src = _source()
    light = _light(src)
    for surface in ("--bg", "--surface", "--surface2"):
        assert _contrast(light["--text-muted"], light[surface]) >= 4.5, surface
    # The script that runs before React must agree, or the page flashes.
    assert f"s.setProperty('--text-muted', '{light['--text-muted']}');" in src


def test_a_tension_shows_its_reason_and_its_answers_are_words():
    src = _source()
    card = src[src.index("function ImplicationCard(") : src.index("function PositumMessage(")]
    assert "{item.reason}" in card
    assert "&#9744;" not in card and "&times;" not in card
    assert "onAccept]" in card and "onContest]" in card


def test_the_working_screen_uses_everyday_words():
    """The formal vocabulary belongs to the record, not to the page — but
    for *tension*, which the information letter, the consent form, the
    review page and the AI's own replies all use."""
    src = _source()
    screen = src[src.index("  // ── Dialogue ──") : src.index("function PositumMessage(")]
    shown = re.findall(r">([^<>{}=]+)<|(?:title|placeholder|aria-label)=\"([^\"]+)\"", screen)
    text = " ".join(a or b for a, b in shown).lower()
    for word in (
        "challenge",
        "commitment",
        "denial",
        "implication",
        "opponent",
        "positum",
        "retract",
    ):
        assert word not in text, word
    assert "Resumed dialectic" not in src


def test_the_page_says_what_a_tension_is_in_the_letters_words():
    src = _source()
    assert "Places where two things you have said may not both hold." in src
    assert "tensions, places where two things you have said may not both hold;" in src


def test_an_accepted_tension_is_not_called_an_accepted_conclusion():
    """The opponent prefers conclusions the person has rejected, so one
    claim can stand under *Claims you reject* and under this heading."""
    src = _source()
    assert "What you agree follows" in src
    assert "conclusion" not in src.lower()


def test_the_card_offers_the_third_answer_and_says_it_closes_nothing():
    """The letter: "You accept, refine or contest each one". A tension
    whose claims are changed or withdrawn is still open."""
    src = _source()
    card = src[src.index("function ImplicationCard(") : src.index("function PositumMessage(")]
    line = card[card.index("{hasText ?") :]
    line = line[: line.index("</p>")]
    assert "'Or change your text.'" in line
    assert "'Or withdraw or reword one of your claims.'" in line
    assert "This stays here until you answer it." in line
    # Only a participant has a text beside the conversation.
    assert "hasText={showWritingPane}" in src

    state = DialecticalState.in_memory("cards")
    state.commit("A is B")
    tid = state.add_tension(["A is B"], ["A is C"])
    state.retract_prop("A is B")
    assert state.focal_tension["id"] == tid


def test_a_respondents_message_is_shown_as_it_is_stored():
    """The participant reviews the stored transcript before release, and an
    administrator reads it through the same component."""
    src = _source()
    at = src.index("function Message(")
    message = src[at : src.index("function AdminInvitesTab(", at)]
    assert "}}>{msg.content}</div>" in message
    assert ".replace(" not in message


def test_a_button_still_sends_the_protocols_own_words():
    """The opponent's prompt and the exports rely on these exact messages."""
    src = _source()
    for message in ("`I accept tension T${t.id}.`", "`I contest tension T${t.id}.`"):
        assert message in src, message
    assert '`I retract: "${prop}".`' in src
