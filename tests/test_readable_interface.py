"""The working screen can be read and operated in the default (light) theme.

A walk-through on 2026-12-29 found labels at 1.3:1 to 2.4:1 against the
light background, and Accept / Contest as two unlabelled 8-pixel symbols."""

import re
from pathlib import Path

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
