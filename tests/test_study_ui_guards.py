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
    for title in ("Show your claims", "Show tensions"):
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


def test_the_study_tab_carries_the_model_and_probe_checks():
    """The session protocol's two checks before a first session — the
    designated model is active, the block's probe run was completed —
    are on the Study tab: the panel, the block marker on a participant's
    row, and the model marker on a session's."""
    src = _source()
    assert "<StudyModelPanel fs={fs} studyId={studyId}" in src
    panel = src[
        src.index("function StudyModelPanel(") : src.index("function AdminEnrolmentPanel(")
    ]
    for path in (
        "${base}/model`",
        "${base}/model/check`",
        "${base}/probe/set`",
        "${base}/probe/runs`",
    ):
        assert path in panel, path
    for words in ("CHECK NOW", "RUN A BASELINE RUN", "RUN BEFORE BLOCK", "counted as spurious"):
        assert words in panel, words
    assert "no probe run yet" in src and "probe run ✓" in src
    assert "MODEL DIFFERS: {se.model.differs.join(', ')}" in src
    # Nothing outside that panel calls the model or probe routes — a
    # participant's screen least of all.
    for path in ("/model/check", "/probe/set", "/probe/runs"):
        assert src.count(path) == panel.count(path), path


def test_the_documented_example_probe_set_is_a_valid_one():
    """`docs/probe-set-example.json` is what the runbook's practice run
    uploads and what the Study Guide points to: it has to parse."""
    from elenchus import drift_probe

    path = INDEX.parents[3] / "docs" / "probe-set-example.json"
    spec = drift_probe.parse_set(path.read_text(encoding="utf-8"))
    assert len(spec["items"]) == 4
    assert sum(1 for i in spec["items"] if not i["expect_tension"]) == 2
    assert "practice only" in spec["name"]


def test_the_consent_page_is_reached_without_an_account_and_says_nothing_it_was_not_given():
    """A consent link shows the consent form before any sign-in, and
    stays in the address bar so the page can be reloaded and printed. The
    page calls only the public consent routes; a session link held for
    consent says so and does not fall through to an old cookie."""
    src = _source()
    assert "url.searchParams.get('consent')" in src
    assert "if (phase === 'consent') {" in src and "<ConsentPage token={consentToken} />" in src
    # The consent branch comes before the study link and the cookie check.
    assert src.index("if (consentTok) {") < src.index("if (studyToken) {")
    assert "e.detail.status === 'consent_required'" in src
    page = src[src.index("function ConsentPage(") : src.index("function ParticipantPage(")]
    assert "const url = '/api/consent/~'" in page and "withCode(token" in page
    assert "/api/admin" not in page and "/api/study" not in page and "/api/auth" not in page
    # The form itself is one component, shared with the participant's page.
    body = src[src.index("function ConsentFormBody(") : src.index("function ConsentPage(")]
    assert "<ConsentFormBody fs={fs} view={view}" in page
    assert "GIVE MY CONSENT" in body and 'htmlFor="consent-typed-name"' in body
    assert "/api/" not in body


def test_the_participants_page_is_one_link_for_the_whole_study():
    """`/#p=<token>` is the participant's own page (participant_page.py):
    reached before any sign-in, it calls only its own public routes, and
    it starts a session by handing the browser that session's own link.
    The roster offers that one link to send; a finished session leads
    back to it."""
    src = _source()
    assert "inHash.get('p') || url.searchParams.get('p')" in src
    assert "if (phase === 'page') {" in src and "<ParticipantPage token={pageToken} />" in src
    # Before the study link and the cookie check, as the consent link is.
    assert src.index("if (pageTok) {") < src.index("if (studyToken) {")
    page = src[src.index("function ParticipantPage(") : src.index("function AuthGate()")]
    assert "const url = '/api/participant/~'" in page and "withCode(token" in page
    assert "/api/admin" not in page and "/api/study" not in page and "/api/auth" not in page
    assert "linkTo('study', s.start)" in page
    for words in ("START SESSION", "CONTINUE SESSION", "Keep the link", "Your sessions"):
        assert words in page, words
    # It never shows what the server never sends: no topic, no condition.
    assert "topic" not in page and "condition" not in page
    panel = src[src.index("function AdminEnrolmentPanel(") :]
    assert "COPY THEIR LINK" in panel and "MAKE THEIR LINK" in panel
    assert "fullLinkTo('p', token)" in panel
    assert "RETURN TO YOUR STUDY PAGE" in src
    assert "linkTo('p', studySession.participant_page_token)" in src


def test_the_study_tab_carries_consent():
    src = _source()
    assert "<StudyConsentPanel fs={fs} studyId={studyId}" in src
    panel = src[src.index("function AdminEnrolmentPanel(") :]
    for words in ("COPY CONSENT LINK", "READ THE FORM", "ASK AGAIN", "MAKE THEIR CONSENT LINK"):
        assert words in panel, words
    assert "No consent, no session" in panel
    assert "I MAKE THIS STATEMENT" in src
    assert "fullLinkTo('consent', token)" in src


def test_the_documented_practice_consent_form_is_a_valid_one():
    """`docs/consent-form-example.json` is what the runbook's practice run
    uploads and what the Study Guide points to: it has to parse, and to
    exercise every kind of statement."""
    from elenchus import consent

    path = INDEX.parents[3] / "docs" / "consent-form-example.json"
    spec = consent.parse_form(path.read_text(encoding="utf-8"))
    statements = consent.statements(spec)
    assert [st["required"] for st in statements] == [True, True, True, False, False, False]
    assert {st["use"] for st in statements if st["use"]} == set(consent.USES)
    assert spec["researcher_statement"] and "practice" in spec["title"].lower()


def test_a_judge_is_asked_for_consent_in_their_own_queue():
    """The judges' consent form is completed where the judge already is:
    the queue shows it before any pair, using the same form component as
    the participants', and the staff read it from Panel progress."""
    src = _source()
    queue = src[src.index("function JudgeQueue(") :]
    assert "api('/api/judge/consent')" in queue
    assert "consent.outstanding.length > 0" in queue and "<ConsentFormBody" in queue
    assert "`/api/judge/consent/${form.form_id}`" in queue
    assert queue.index("consent.outstanding.length > 0") < queue.index("<JudgePairQueue")
    # A judge's screens still call nothing but the judge routes.
    judge_ui = src[src.index("function JudgeInterface(") :]
    assert "/api/admin" not in judge_ui and "/api/study" not in judge_ui
    panel = src[
        src.index("function AdminTextJudgingPanel(") : src.index("function AdminJudgingTab(")
    ]
    assert "<th style={th}>consent</th>" in panel
    assert "/judges/${jid}/consent`" in panel and "/ask-again`" in panel
    card = src[src.index("function StudyConsentPanel(") : src.index("function ConsentDetail(")]
    assert "audience === 'judge'" in card and "info.judge_form" in card


def test_withdrawal_is_on_the_roster_and_erasure_needs_the_code_typed():
    """Stopping is recorded from the participant's row by whoever runs
    the session; erasing is offered to an administrator only, behind the
    code typed out; the log is shown with what the application cannot
    reach; the participant's page says they have withdrawn."""
    src = _source()
    panel = src[
        src.index("function AdminEnrolmentPanel(") : src.index("function AdminTextJudgingPanel(")
    ]
    assert "/participants/${pt.id}/withdraw`" in panel and "/withdrawals`" in panel
    assert "disabled={!isAdmin} checked={wd.data === 'erased'}" in panel
    assert "wd.confirm.trim() !== pt.participant_code" in panel
    for words in ("RECORD THE WITHDRAWAL", "ERASE THEIR DATA", "This cannot be undone",
                  "What the application cannot reach", "WITHDREW — DATA ERASED"):  # fmt: skip
        assert words in panel, words
    judging = src[
        src.index("function AdminTextJudgingPanel(") : src.index("function AdminJudgingTab(")
    ]
    assert "/judges/${j.judge_actor_id}/withdraw`" in judging
    page = src[src.index("function ParticipantPage(") : src.index("function AuthGate()")]
    assert "view.withdrawn" in page and "You have withdrawn from this study" in page


def test_the_coverage_checklist_is_a_step_of_its_own_after_the_ratings():
    """The rating form has no checklist on it — a judge who has read the
    checklist would not rate coverage independently of it. The checklist
    is its own screen, reached from the queue once the pass is open; the
    rating form goes read-only then; staff open the pass from the Judging
    tab with a warning that it cannot be undone."""
    src = _source()
    form = src[
        src.index("function JudgeRatePair(") : src.index(
            "// The checklist pass (coverage_checklist.py)"
        )
    ]
    assert "checklist" not in form.replace("checklist step", "")
    assert "const locked = !!data.locked;" in form and "LOCKED" in form
    step = src[src.index("function JudgeChecklists(") : src.index("function JudgeGuesses(")]
    assert "api('/api/judge/checklists')" in step and "SAVE THIS CHECKLIST" in step
    assert "item.checklist.points.map" in step and "/api/admin" not in step
    queue = src[src.index("function JudgePairQueue(") : src.index("function JudgeRatePair(")]
    assert "checklist.waiting_for_staff" in queue and "onChecklist" in queue
    # The checklist banner comes before the guess banner: the guess stays last.
    assert queue.index("checklist.open && checklist.done < checklist.required") < queue.index(
        "guessing && guessing.open"
    )
    panel = src[
        src.index("function AdminTextJudgingPanel(") : src.index("function AdminJudgingTab(")
    ]
    assert "/checklist/open-pass`" in panel and "This cannot be undone" in panel
    assert "/checklist`" in panel and "COVERAGE CHECKLIST" in panel
    assert "<th style={th}>checklists</th>" in panel


def test_the_participants_review_is_on_their_own_page_and_the_release_is_the_admins():
    """The material review calls only its own public route, shows the
    deadline, and lets a passage be struck out by clicking it; the last
    screen of the last session says where it is. The open release is
    offered to administrators only, and says when it would be partial."""
    src = _source()
    review = src[src.index("function MaterialReview(") : src.index("function ParticipantPage(")]
    assert "const url = '/api/participant/~/material'" in review and "withCode(token" in review
    for forbidden in ("/api/admin", "/api/study", "/api/auth"):
        assert forbidden not in review, forbidden
    for words in (
        "withhold this item entirely",
        "SAVE MY CHOICES",
        "I HAVE FINISHED",
        "view.closes_at_utc",
    ):
        assert words in review, words
    assert "toggleUnit(item.key, u.i)" in review
    page = src[src.index("function ParticipantPage(") : src.index("function AuthGate()")]
    assert "<MaterialReview fs={fs} token={token} />" in page and "LOOK OVER YOUR MATERIAL" in page
    assert "studySession.material_review" in src
    panel = src[src.index("function OpenReleasePanel(") : src.index("function ConsentDetail(")]
    assert "BUILD A PARTIAL RELEASE" in panel and "cannot be recalled" in panel
    assert "{isAdmin && studyId && (\n        <OpenReleasePanel" in src
    roster = src[
        src.index("function AdminEnrolmentPanel(") : src.index("function AdminTextJudgingPanel(")
    ]
    assert "OPEN THEIR REVIEW" in roster and "/review/open`" in roster


def test_the_protocol_log_and_the_move_log_are_in_the_page():
    """The Study tab has the one log the data management plan describes,
    with a form that asks for a code and never a name; in the review, a
    claim struck from the record is struck from the move log too; and the
    release card says the archive is not yet what is deposited."""
    src = _source()
    panel = src[src.index("function ProtocolLogPanel(") : src.index("function OpenReleasePanel(")]
    assert "/protocol-log`" in panel and "ADD TO THE LOG" in panel
    assert "never a name" in panel and "never edited or removed" in panel
    assert "<ProtocolLogPanel fs={fs} studyId={studyId}" in src
    review = src[src.index("function MaterialReview(") : src.index("function ParticipantPage(")]
    assert "key.replace('.record', '.moves')" in review and "u.ref === ref" in review
    release = src[src.index("function OpenReleasePanel(") : src.index("function ConsentDetail(")]
    assert "before de-identification" in release and "not yet what is deposited" in release


def _writing_pane(src: str) -> str:
    return src[src.index("function WritingPane(") : src.index("function NotLoaded(")]


def test_the_editor_reads_as_editable_all_session():
    """The text can be edited throughout, and the page has to say so: until
    0.32.0 the one line about it went away with the first draft, over an
    editor the colour of the page behind it, and testers took it for
    closed."""
    src = _source()
    pane = _writing_pane(src)
    assert "Edit your text at any time. The AI reads it as it stands each time you send." in src
    at = pane.index("{STUDY_EDIT_ANY_TIME}")
    assert "{!positumPending && (" in pane[at - 260 : at]
    # The editor looks like the message box: the surface, on the page.
    editor = pane[pane.index("data-study-editor") : pane.index("SEND MY CHANGES")]
    assert "background: 'var(--surface)', border: '1px solid var(--border)'" in editor
    assert "minHeight: 0, background: 'var(--bg)'," in pane
    # The task folds away once the dialogue has begun, and can be opened.
    assert "setBriefOpen(positumPending)" in pane and "'SHOW TASK'" in pane


def test_a_topic_of_ones_own_is_worked_on_in_the_same_pane():
    """Outside a study the working screen is the study's (Elenchus
    condition): it opens from a first draft in the same pane, which stays.
    Only what belongs to a session is missing."""
    src = _source()
    pane = _writing_pane(src)
    assert src.count("<WritingPane ") == 1
    assert "setView('positum')" not in src and "submitPositum" not in src
    # Its own object: no clock, pause, warnings or end can reach it.
    at = src.index("  const writing = isParticipant")
    own = src[at : src.index("  const showWritingPane", at)]
    fields = "{ id: current, state: 'own', topic_title: state?.name || current, ...ownText }"
    assert fields in own
    # It is not rated, and need not be an introduction: a brief of its own.
    assert "{own ? OWN_TOPIC_BRIEF : STUDY_TASK_INSTRUCTION}" in pane
    at = src.index("const OWN_TOPIC_BRIEF =")
    brief = src[at : src.index(";", at)]
    assert "rated" not in brief and "introduction" not in brief and "study" not in brief
    # The pane knows no route of its own: it is told where the text is.
    assert "/api/" not in pane and "dxPath" not in pane


def test_leaving_a_topic_saves_the_text_first():
    """The pane saves a moment after typing stops; a participant cannot
    leave the screen in that moment, the owner of a topic can."""
    src = _source()
    at = src.index("  const leaveDialectic = async (to) =>")
    leave = src[at : src.index("  };", at)]
    assert leave.index("await textIsSaved()") < leave.index("setCurrent(null)")
    # The editor is emptied only once the pane that saves it is gone.
    assert leave.index("setCurrent(null)") < leave.index("setStudyText('')")
    assert "leaveDialectic('home')" in src and "leaveDialectic('admin')" in src
    assert "if (await textIsSaved()) logout();" in src


def test_an_edit_can_be_sent_by_itself_in_both_conditions():
    """The writing pane is the same in both conditions (see its header), so
    nothing in it may depend on the condition — this button included."""
    src = _source()
    pane = _writing_pane(src)
    assert "SEND MY CHANGES" in pane and "{unread && (" in pane
    assert "condition" not in pane and "isBaseline" not in pane
    assert "sendMessage(STUDY_REVISED_MESSAGE, { action: 'revise' });" in src
    assert """const STUDY_REVISED_MESSAGE = "I've revised my text.";""" in src
    # Every turn saves the text first and learns which draft was read.
    assert src.count("dxPath('/message')") == 1
    assert src.count("await postTurn(") == 4
    # The tutorial asks for one.
    assert "<b>Now try an edit.</b>" in pane and "const practiseEdit = isTutorial" in pane


def test_what_was_read_from_the_text_is_never_shown_in_the_baseline():
    """The baseline keeps no position: no claims, so no line about them."""
    src = _source()
    assert "{isOpp && !baseline && msg.fromText && (" in src
    assert src.count("describeReading(") == 2


def test_finish_says_when_the_model_has_not_read_the_text():
    src = _source()
    at = src.index("const studyFinish = async")
    finish = src[at : src.index("const studyAdvance", at)]
    assert "The AI has not read your latest changes." in finish
    assert "The AI has not read your text yet." in finish
    assert "type: 'unread_text_warning', finished: finished ? 1 : 0" in finish
    # Asked before anything is submitted, and noted before the record closes.
    assert finish.index("confirm(prompt)") < finish.index("if (noted) await noted;")
    assert finish.index("if (noted) await noted;") < finish.index("/api/study/session/finish")
