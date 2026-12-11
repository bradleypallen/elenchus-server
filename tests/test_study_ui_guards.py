"""Static guards on the single-file frontend for the study's two
conditions. The UI has no test harness of its own, so these read the
source: they pin the invariants a browser session confirmed, and fail
loudly if a later edit re-introduces a leak.

The baseline condition must show no formal apparatus — no position or
implications pane, no badges to open them — whatever this browser's stored
preference says. The panes' open state is a `localStorage` preference,
so without this a crossover participant who opened a pane in their
Elenchus session saw empty "Commitments" / "No implications yet" panes in
their baseline session, with no way to close them.
"""

from __future__ import annotations

import re
from pathlib import Path

from elenchus import text_judging

INDEX = Path(__file__).resolve().parents[1] / "src" / "elenchus" / "static" / "index.html"


def _source() -> str:
    return INDEX.read_text(encoding="utf-8")


def test_baseline_never_shows_the_formal_panes():
    src = _source()
    assert "const showLeft = leftVisible && !isBaseline;" in src
    assert "const showRight = rightVisible && !isBaseline;" in src
    # Every place a pane (or its drag handle) is rendered goes through the
    # effective flag, never the stored preference directly.
    assert "{leftVisible && (" not in src and "{rightVisible && (" not in src
    assert src.count("{showLeft && (") == 2 and src.count("{showRight && (") == 2
    # The grid reserves no columns for panes that aren't shown.
    grid = re.search(r"const gridCols = \[(.*?)\]\.filter", src, re.S).group(1)
    assert "leftVisible" not in grid and "rightVisible" not in grid
    assert "showLeft" in grid and "showRight" in grid


def test_baseline_has_no_pane_badges():
    src = _source()
    # The two header badges are each inside a `!isBaseline` guard.
    for title in ("Show position pane", "Show implications pane"):
        at = src.index(title)
        assert "{!isBaseline && (" in src[at - 400 : at], title


def test_task_brief_names_the_four_rating_dimensions():
    """The registration (§2.5) says participants are told the four rating
    dimensions in the task brief. The brief must name them in the rubric's
    own words, and the welcome page must carry the same sentence, so a
    dimension can't be renamed without the brief following."""
    src = _source()
    at = src.index("const STUDY_RATED_ON =")
    sentence = src[at : src.index(";", at)].lower()
    phrases = {
        "coverage": "coverage",
        "correctness": "correctness",
        "concision": "concision",
        "reasoning": "reasoning holds together",
    }
    assert {d["key"] for d in text_judging.DIMENSIONS} == set(phrases)
    for key, phrase in phrases.items():
        assert phrase in sentence, key
    # The brief beside the editor ends with the sentence ...
    at = src.index("const STUDY_TASK_INSTRUCTION =")
    assert "+ STUDY_RATED_ON;" in src[at : src.index(";", at) + 1]
    # ... and the welcome page says it before the tutorial.
    assert "the finished text is yours. {STUDY_RATED_ON}" in src


def test_a_paused_session_locks_the_working_screen():
    """While the administrator has the clock stopped (session_clock.py)
    nothing is typed or sent: the overlay covers the screen, the editor
    and the message box are disabled, FINISH does nothing, and the clock
    does not tick. The page learns of a pause by asking, and of a session
    closed while paused by the same question failing."""
    src = _source()
    assert "{studyPaused && <StudyPausedOverlay fs={fs} />}" in src
    assert "disabled={loading || positumPending || studyPaused}" in src
    assert "disabled={!loaded || timeUp || paused}" in src
    assert "if (studyBusy || studyPaused) return;" in src
    assert "if (paused) { setElapsed(serverElapsed); return; }" in src
    assert "api('/api/study/session/clock')" in src
    assert "if (e.status === 404 && refreshRef.current) refreshRef.current();" in src
    # A turn refused because of a pause tells the app to ask at once.
    assert "new CustomEvent('elenchus:task-paused')" in src
    assert "window.addEventListener('elenchus:task-paused', pollClock)" in src


def test_only_staff_screens_can_touch_a_clock():
    """Pause, resume and give-back are on the roster. The participant's
    side of the page never calls them: a pause is a break asked for on
    the call, not time off the clock to work in."""
    src = _source()
    panel = src.index("function AdminEnrolmentPanel(")
    for path in ("/clock/${act}", "sessions/${sessionId}/log", "sessions/${sheet.session_id}/log"):
        assert path in src[panel:], path
        assert path not in src[:panel], path
