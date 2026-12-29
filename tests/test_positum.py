"""The text as the positum (design-notes/text-as-positum.md).

In the study flow the participant's first draft opens the dialogue, the
dialogue is locked until it exists, every later turn carries the current
draft (and the draft the model saw last time), and in the Elenchus
condition a speech act the opponent reads off the text is logged with
source 'text'. A dialectic outside a study is worked on in the same way,
without the session's clock and end.
"""

from __future__ import annotations

import contextlib
import io
import json
import tarfile

import pytest
from fastapi.testclient import TestClient

from elenchus import auth, integrity, pdf_report, study_text
from elenchus import server as srv
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.llm_client import ChatCategory, ChatResult
from elenchus.server import app
from elenchus.turn_log import list_state_events, list_turns, record_turn

POSITUM = (
    "Tides are the periodic rise and fall of sea level. They are driven mainly by the "
    "Moon's gravity, and less by the Sun's. Spring tides occur at new and full moon, when "
    "the two pull together. Neap tides occur at the quarters, when they pull across each "
    "other. The range of a tide also depends on the shape of the coast and the sea floor."
)
SHORT = "Tides rise and fall."


class RecordingClient:
    """A canned model that keeps every request it was shown. Answers the
    opponent with a JSON turn that may carry a text-sourced act."""

    model = "sim-canned"

    def __init__(self):
        self.requests: list[tuple[list[dict], str]] = []
        self.next_acts: list[dict] = []
        self.next_tensions: list[dict] = []
        self.fail_next = 0
        self.prose_next = False

    def _respond(self, messages, system) -> ChatResult:
        self.requests.append((messages, system or ""))
        if self.fail_next:
            self.fail_next -= 1
            return ChatResult(
                category=ChatCategory.RATE_LIMIT,
                text="",
                attempts=4,
                latency_ms=1,
                error_message="busy",
                model=self.model,
            )
        if "prover-skeptic" in (system or ""):
            acts, self.next_acts = self.next_acts, []
            tensions, self.next_tensions = self.next_tensions, []
            text = json.dumps(
                {"speech_acts": acts, "new_tensions": tensions, "response": "Noted. Go on."}
            )
            if self.prose_next:
                self.prose_next, text = False, "Noted. Go on."
        else:
            text = "Here is a suggestion for your second paragraph."
        return ChatResult(
            category=ChatCategory.SUCCESS,
            text=text,
            attempts=1,
            latency_ms=1,
            prompt_tokens=10,
            completion_tokens=5,
            model=self.model,
        )

    def chat(self, messages, *, system=None, max_tokens=2000, model=None, output_schema=None):
        return self._respond(messages, system)

    async def achat(
        self, messages, *, system=None, max_tokens=2000, model=None, output_schema=None
    ):
        return self._respond(messages, system)

    def last_user_content(self) -> str:
        messages, _ = self.requests[-1]
        return messages[-1]["content"]


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "study_texts",
            "participant_session_tokens",
            "study_participants",
            "study_configs",
            "usage",
            "auth_sessions",
            "sessions",
            "bases",
            "actors",
        ):
            con.execute(f"DELETE FROM {table}")
    for _name, handle in list(reg._handles.items()):
        with contextlib.suppress(Exception):
            handle.state.base.con.close()
    reg._handles.clear()
    yield


@pytest.fixture
def llm(monkeypatch):
    client = RecordingClient()
    monkeypatch.setattr(srv.opponent, "_llm_client", client)
    return client


def _con():
    return get_registry().platform_con()


def _participant(condition: str) -> tuple[TestClient, dict]:
    """A participant in the task state, with the task base created."""
    researcher_id = pdb.create_actor(
        _con(), kind="researcher", email="r@example.com", display_name="R", password_hash="h"
    )
    researcher = TestClient(app)
    researcher.cookies.set(auth.SESSION_COOKIE, auth.create_session(researcher_id))
    researcher.put(
        "/api/admin/study/P/config",
        json={"topic_a_title": "Tides", "topic_b_title": "Clouds", "min_gap_hours": 0},
    )
    token = researcher.post(
        "/api/admin/study/tokens",
        json={"study_id": "P", "condition": condition, "display_name": "Pat"},
    ).json()["token"]
    p = TestClient(app)
    assert p.post(f"/api/study/{token}").status_code == 200
    return p, {"researcher": researcher}


def _in_task(p: TestClient) -> str:
    p.post("/api/study/session/begin-tutorial")
    body = p.post("/api/study/session/begin-task").json()
    return body["task_base_id"]


def _save(p: TestClient, text: str) -> None:
    assert p.put("/api/study/session/text", json={"content": text}).status_code == 200


class TestTheGate:
    def test_no_dialogue_before_the_first_draft(self, llm):
        p, _ = _participant("elenchus")
        base = _in_task(p)
        session = p.get("/api/study/session").json()
        assert session["positum_done"] is False
        assert session["positum_min"] == {"words": 50, "sentences": 3}
        r = p.post(f"/api/dialectics/{base}/message", json={"message": "hello"})
        assert r.status_code == 409 and r.json()["detail"]["positum_required"] is True
        assert llm.requests == []

    def test_a_short_draft_is_refused(self, llm):
        p, _ = _participant("elenchus")
        _in_task(p)
        _save(p, SHORT)
        r = p.post("/api/study/session/positum")
        assert r.status_code == 422 and r.json()["detail"]["positum_short"] is True
        assert "50 words" in r.json()["detail"]["user_message"]
        assert llm.requests == []

    def test_the_tutorial_has_a_lower_bar(self, llm):
        p, _ = _participant("elenchus")
        p.post("/api/study/session/begin-tutorial")
        assert p.get("/api/study/session").json()["positum_min"] == {"words": 20, "sentences": 2}
        _save(p, "Clouds are water. They float.")
        assert p.post("/api/study/session/positum").status_code == 200

    def test_outside_the_working_states(self, llm):
        p, _ = _participant("elenchus")
        r = p.post("/api/study/session/positum")  # still at the briefing
        assert r.status_code == 409
        assert p.get("/api/study/session").json()["positum_done"] is None


class TestThePositum:
    def test_opens_the_dialogue_from_the_draft(self, llm):
        p, _ = _participant("elenchus")
        base = _in_task(p)
        _save(p, POSITUM)
        r = p.post("/api/study/session/positum")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["response"] == "Noted. Go on." and body["condition"] == "elenchus"
        assert body["session"]["positum_done"] is True
        # The model was shown the draft as the positum, with the state.
        content = llm.last_user_content()
        assert "RESPONDENT'S FIRST DRAFT (the positum" in content and POSITUM in content
        assert "CURRENT DRAFT" not in content
        # Recorded: a positum snapshot, the turn's draft id, the draft in request_content.
        handle = get_registry().get_handle(base)
        bcon = handle.state.base.con
        snap = study_text.positum_snapshot(bcon)
        assert snap and snap["content"] == POSITUM
        (turn,) = list_turns(bcon)
        assert turn["draft_snapshot_id"] == snap["id"] and POSITUM in turn["request_content"]
        # The positum is the first user message of the conversation.
        conversation = handle.state.get_conversation()
        assert conversation[0]["role"] == "user" and conversation[0]["content"] == POSITUM
        # Once only.
        assert p.post("/api/study/session/positum").status_code == 409

    def test_later_turns_carry_the_current_and_previous_drafts(self, llm):
        p, _ = _participant("elenchus")
        base = _in_task(p)
        _save(p, POSITUM)
        assert p.post("/api/study/session/positum").status_code == 200
        # Unchanged draft: the model is told so.
        r = p.post(f"/api/dialectics/{base}/message", json={"message": "What next?"})
        assert r.status_code == 200, r.text
        content = llm.last_user_content()
        assert "CURRENT DRAFT (the respondent's introduction as it stands)" in content
        assert "(unchanged since your last turn)" in content
        assert 'RESPONDENT SAYS: "What next?"' in content
        # Changed draft: both versions are shown.
        revised = POSITUM + " Tidal bores occur in some estuaries."
        _save(p, revised)
        r = p.post(f"/api/dialectics/{base}/message", json={"message": "I added a sentence."})
        assert r.status_code == 200
        content = llm.last_user_content()
        assert "PREVIOUS DRAFT (as of your last turn)" in content
        assert "Tidal bores" in content.split("PREVIOUS DRAFT")[0]
        assert "Tidal bores" not in content.split("PREVIOUS DRAFT")[1]
        bcon = get_registry().get_handle(base).state.base.con
        turns = list_turns(bcon)
        ids = [t["draft_snapshot_id"] for t in turns]
        assert len(ids) == 3 and ids[0] == ids[1] and ids[2] > ids[1]

    def test_the_baseline_sees_the_draft_too(self, llm):
        p, _ = _participant("baseline")
        base = _in_task(p)
        _save(p, POSITUM)
        r = p.post("/api/study/session/positum")
        assert r.status_code == 200 and r.json()["condition"] == "baseline"
        content = llm.last_user_content()
        assert (
            content.startswith("Here is my first draft of the introduction:")
            and POSITUM in content
        )
        assert "prover-skeptic" not in llm.requests[-1][1]
        _save(p, POSITUM + " More.")
        r = p.post(f"/api/dialectics/{base}/message", json={"message": "Tighten paragraph two?"})
        assert r.status_code == 200
        content = llm.last_user_content()
        assert content.startswith("MY DRAFT AS IT STANDS (changed since your last reply):")
        assert content.endswith("Tighten paragraph two?")

    def test_an_act_read_off_the_text_is_logged_as_such(self, llm):
        p, _ = _participant("elenchus")
        base = _in_task(p)
        _save(p, POSITUM)
        llm.next_acts = [{"type": "COMMIT", "proposition": "Tides are driven mainly by the Moon"}]
        assert p.post("/api/study/session/positum").status_code == 200
        _save(p, POSITUM + " Tidal bores occur in some estuaries.")
        llm.next_acts = [
            {
                "type": "COMMIT",
                "proposition": "Tidal bores occur in some estuaries",
                "source": "text",
            },
            {"type": "COMMIT", "proposition": "The Sun matters less than the Moon"},
        ]
        assert (
            p.post(
                f"/api/dialectics/{base}/message", json={"message": "See the new line."}
            ).status_code
            == 200
        )
        bcon = get_registry().get_handle(base).state.base.con
        by_source = {
            (e["payload"].get("proposition"), e["source"])
            for e in list_state_events(bcon)
            if e["event_type"] == "COMMIT"
        }
        assert ("Tidal bores occur in some estuaries", "text") in by_source
        assert ("The Sun matters less than the Moon", "opponent") in by_source
        assert ("Tides are driven mainly by the Moon", "opponent") in by_source
        state = get_registry().get_handle(base).state.to_dict()
        assert "Tidal bores occur in some estuaries" in state["commitments"]

    def test_a_tension_is_the_opponents_whatever_it_was_raised_beside(self, llm):
        """Until 0.32.0 a tension proposed on a turn whose last act was read
        off the text was logged as coming from the text too."""
        p, _ = _participant("elenchus")
        base = _in_task(p)
        _save(p, POSITUM)
        llm.next_acts = [{"type": "COMMIT", "proposition": "A", "source": "text"}]
        llm.next_tensions = [
            {"gamma": ["A"], "delta": ["B"], "reason": "why"},
            {"gamma": [], "delta": [], "reason": "empty, so dropped"},
        ]
        assert p.post("/api/study/session/positum").status_code == 200
        events = [
            (e["event_type"], e["source"], e["outcome"])
            for e in list_state_events(get_registry().get_handle(base).state.base.con)
        ]
        assert events == [
            ("COMMIT", "text", "applied"),
            ("PROPOSE_TENSION", "opponent", "applied"),
            ("PROPOSE_TENSION", "opponent", "dropped"),
        ]

    def test_the_task_clock_still_rules(self, llm, monkeypatch):
        p, _ = _participant("elenchus")
        _in_task(p)
        _save(p, POSITUM)
        monkeypatch.setattr(srv, "_time_is_up", lambda session: True)
        r = p.post("/api/study/session/positum")
        assert r.status_code == 409 and r.json()["detail"]["task_ended"] is True


def _say(p: TestClient, base: str, message: str = "Go on.", **extra) -> dict:
    r = p.post(f"/api/dialectics/{base}/message", json={"message": message, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def _begun(condition: str = "elenchus") -> tuple[TestClient, str]:
    p, _ = _participant(condition)
    base = _in_task(p)
    _save(p, POSITUM)
    assert p.post("/api/study/session/positum").status_code == 200
    return p, base


def _bcon(base: str):
    return get_registry().get_handle(base).state.base.con


class TestAFailedOpening:
    """The model call behind *Begin dialogue* can fail (a busy provider).
    Until 0.32.0 the dialogue then counted as begun: a second press was
    refused, and the message box stayed locked until a reload."""

    def test_the_button_works_again(self, llm):
        p, _ = _participant("elenchus")
        base = _in_task(p)
        _save(p, POSITUM)
        llm.fail_next = 1
        r = p.post("/api/study/session/positum")
        assert r.status_code >= 429 and r.json()["detail"]["user_message"]
        assert p.get("/api/study/session").json()["positum_done"] is False
        assert p.get("/api/study/session/text").json()["read_content"] is None
        # Not begun, so there is nothing to send a message to either.
        assert p.post(f"/api/dialectics/{base}/message", json={"message": "hi"}).status_code == 409
        # They may well write on before pressing again: that draft opens it.
        better = POSITUM + " Tidal bores occur in some estuaries."
        _save(p, better)
        r = p.post("/api/study/session/positum")
        assert r.status_code == 200, r.text
        assert r.json()["session"]["positum_done"] is True and r.json()["text_read"] == better
        assert "RESPONDENT'S FIRST DRAFT" in llm.last_user_content()
        assert study_text.positum_snapshot(_bcon(base))["content"] == better
        assert [t["outcome"] for t in list_turns(_bcon(base))] == ["llm_error", "ok"]
        # And once only, said in a way the page can act on.
        r = p.post("/api/study/session/positum")
        assert r.status_code == 409 and r.json()["detail"]["already_begun"] is True

    def test_a_second_press_while_the_first_is_with_the_model(self, llm):
        p, _ = _participant("elenchus")
        base = _in_task(p)
        _save(p, POSITUM)
        srv._opening_dialogue.add(base)
        try:
            r = p.post("/api/study/session/positum")
        finally:
            srv._opening_dialogue.discard(base)
        assert r.status_code == 409 and "still reading" in r.json()["detail"]["user_message"]
        assert "already_begun" not in r.json()["detail"] and llm.requests == []
        # The mark is taken off whether the call succeeds or fails.
        llm.fail_next = 1
        p.post("/api/study/session/positum")
        assert srv._opening_dialogue == set()
        assert p.post("/api/study/session/positum").status_code == 200
        assert srv._opening_dialogue == set()

    def test_a_dialogue_an_earlier_release_let_begin_stays_begun(self, llm):
        """There the failed opening was followed by a message, on a draft
        edited since: the dialogue has begun, and is not asked for again."""
        p, _ = _participant("elenchus")
        base = _in_task(p)
        _save(p, POSITUM)
        llm.fail_next = 1
        p.post("/api/study/session/positum")
        later = study_text.save_snapshot(_bcon(base), POSITUM + " More.", trigger="autosave")
        record_turn(_bcon(base), mode="elenchus", user_message="hi", draft_snapshot_id=later["id"])
        assert p.get("/api/study/session").json()["positum_done"] is True


class TestWhatTheModelHasRead:
    def test_the_page_is_told_which_draft_was_read(self, llm):
        p, base = _begun()
        assert p.get("/api/study/session/text").json()["read_content"] == POSITUM
        revised = POSITUM + " Tidal bores occur in some estuaries."
        _save(p, revised)
        got = p.get("/api/study/session/text").json()
        assert (got["content"], got["read_content"]) == (revised, POSITUM)
        assert _say(p, base)["text_read"] == revised
        assert p.get("/api/study/session/text").json()["read_content"] == revised

    def test_an_edit_sent_with_a_failed_call_is_still_a_change(self, llm):
        p, base = _begun()
        _save(p, POSITUM + " Tidal bores occur in some estuaries.")
        llm.fail_next = 1
        r = p.post(f"/api/dialectics/{base}/message", json={"message": "See the new line."})
        assert r.status_code >= 429
        assert p.get("/api/study/session/text").json()["read_content"] == POSITUM
        _say(p, base, "See the new line.")
        content = llm.last_user_content()
        assert "PREVIOUS DRAFT (as of your last turn)" in content
        assert "unchanged since your last turn" not in content


class TestSendingTheChangeByItself:
    """*Send my changes*: a turn with the text as it stands and nothing
    typed, told apart in the log by its context."""

    @pytest.mark.parametrize("condition", ["elenchus", "baseline"])
    def test_in_both_conditions(self, llm, condition):
        p, base = _begun(condition)
        _save(p, POSITUM + " Tidal bores occur in some estuaries.")
        _say(p, base, "I've revised my text.", context={"action": "revise"})
        content = llm.last_user_content()
        assert "Tidal bores" in content and "I've revised my text." in content
        # Recorded, never sent: no note about a button in either.
        assert "[NOTE:" not in content and "revise" not in content.replace("revised", "")
        opening, turn = list_turns(_bcon(base))
        assert opening["action_context"] is None
        assert turn["action_context"] == {"action": "revise"}
        assert turn["user_message"] == "I've revised my text."


class TestWhatWasReadOffTheText:
    def test_counts_what_was_recorded(self, llm):
        p, _ = _participant("elenchus")
        base = _in_task(p)
        _save(p, POSITUM)
        llm.next_acts = [
            {"type": "COMMIT", "proposition": c, "source": "text"} for c in ("A", "B", "C")
        ] + [{"type": "DENY", "proposition": "N", "source": "text"}]
        first = p.post("/api/study/session/positum").json()["from_text"]
        assert first["first"] is True
        assert (first["added"], first["denied"], first["reworded"], first["withdrawn"]) == (
            3,
            1,
            0,
            0,
        )
        # One of each, and what is not the text's or changes nothing.
        _save(p, POSITUM + " And more.")
        llm.next_acts = [
            {"type": "COMMIT", "proposition": "D", "source": "text"},
            {"type": "COMMIT", "proposition": "A", "source": "text"},  # held already
            {"type": "COMMIT", "proposition": "E"},  # said, not written
            {"type": "RETRACT", "proposition": "B", "source": "text"},
            {"type": "RETRACT", "proposition": "never held", "source": "text"},
            {"type": "REFINE", "old_proposition": "C", "proposition": "C2", "source": "text"},
        ]
        got = _say(p, base)["from_text"]
        assert got["first"] is False
        assert (got["added"], got["denied"], got["reworded"], got["withdrawn"]) == (1, 0, 1, 1)
        # A reload shows under each reply what the turn itself showed.
        conversation = p.get(f"/api/dialectics/{base}").json()["conversation"]
        assert [set(m) for m in conversation] == [
            {"role", "content"},
            {"role", "content", "from_text"},
        ] * 2
        again = conversation[3]["from_text"]
        assert {k: again[k] for k in ("added", "reworded", "withdrawn")} == {
            "added": 1,
            "reworded": 1,
            "withdrawn": 1,
        }

    def test_a_change_of_style_says_that_nothing_changed(self, llm):
        p, base = _begun()
        _save(p, POSITUM.replace("They are", "These are"))
        got = _say(p, base)["from_text"]
        assert not any(got[k] for k in ("added", "denied", "reworded", "withdrawn"))

    def test_silent_when_there_is_nothing_to_say(self, llm):
        p, base = _begun()
        assert _say(p, base)["from_text"] is None  # the text did not change
        _save(p, POSITUM + "  \n")
        assert _say(p, base)["from_text"] is None  # nor by a trailing space
        _save(p, POSITUM + " More.")
        llm.prose_next = True  # nothing was recorded from this reply at all
        assert _say(p, base)["from_text"] is None

    def test_never_in_the_baseline(self, llm):
        p, base = _begun("baseline")
        _save(p, POSITUM + " More.")
        assert _say(p, base)["from_text"] is None
        assert all(
            "from_text" not in m for m in p.get(f"/api/dialectics/{base}").json()["conversation"]
        )


class TestFinishingWithUnreadChanges:
    def _finish(self, p, base, text, caplog):
        with caplog.at_level("INFO", logger="elenchus.server"):
            r = p.post("/api/study/session/finish", json={"content": text})
        assert r.status_code == 200, r.text
        (line,) = [m for m in caplog.messages if m.startswith("Study text submitted")]
        return line, study_text.summary(_bcon(base))

    def test_is_allowed_and_on_the_record(self, llm, caplog):
        p, base = _begun()
        _save(p, POSITUM + " One.")
        _say(p, base, "I've revised my text.", context={"action": "revise"})
        assert study_text.summary(_bcon(base))["submitted_text_read_by_model"] is None
        final = POSITUM + " One. Two."
        _save(p, final)
        r = p.post(
            "/api/study/session/text/events",
            json={"events": [{"type": "unread_text_warning", "finished": 1}]},
        )
        assert r.json() == {"stored": 1}
        (event,) = study_text.list_editor_events(_bcon(base))
        assert event["payload"] == {"finished": 1}
        line, summary = self._finish(p, base, final, caplog)
        assert "read_by_model=False" in line
        assert summary == {
            "turns_with_changed_text": 1,
            "changes_sent_alone": 1,
            "submitted_text_read_by_model": False,
        }
        metrics = integrity._content_metrics(get_registry(), base)
        assert metrics["capture"]["text"] == summary

    def test_read_as_submitted(self, llm, caplog):
        p, base = _begun()
        line, summary = self._finish(p, base, POSITUM + "\n", caplog)
        assert "read_by_model=True" in line
        assert summary["submitted_text_read_by_model"] is True


def _own(kind: str = "user", email: str = "u@example.com") -> TestClient:
    uid = pdb.create_actor(_con(), kind=kind, email=email, display_name="U", password_hash="h")
    u = TestClient(app)
    u.cookies.set(auth.SESSION_COOKIE, auth.create_session(uid))
    return u


def _own_begun(llm, name: str = "mine", text: str = POSITUM) -> TestClient:
    u = _own()
    assert u.post("/api/sessions", json={"name": name, "topic": "Tides"}).status_code == 200
    assert u.put(f"/api/dialectics/{name}/text", json={"content": text}).status_code == 200
    r = u.post(f"/api/dialectics/{name}/positum")
    assert r.status_code == 200, r.text
    return u


class TestADialecticOfOnesOwn:
    def test_sends_the_model_what_a_study_session_does(self, llm):
        """The same writing, the same turns: the Elenchus condition's
        requests and one's own differ in nothing — prompt, state, drafts,
        conversation. What the study tests is what one works with."""
        revised = POSITUM + " Tidal bores occur in some estuaries."

        def work(client, text_url, begin_url, base):
            llm.requests.clear()
            for content in (POSITUM, revised):
                llm.next_acts = [{"type": "COMMIT", "proposition": content[:20], "source": "text"}]
                assert client.put(text_url, json={"content": content}).status_code == 200
                if content == POSITUM:
                    r = client.post(begin_url)
                else:
                    r = client.post(
                        f"/api/dialectics/{base}/message",
                        json={"message": "I've revised my text.", "context": {"action": "revise"}},
                    )
                assert r.status_code == 200, r.text
            shown = r.json()
            turns = list_turns(_bcon(base))
            logged = [(t["mode"], t["system_prompt_sha256"], t["action_context"]) for t in turns]
            return (
                json.loads(json.dumps(llm.requests)),
                {k: shown[k] for k in ("text_read", "speech_acts", "condition")},
                {k: v for k, v in shown["from_text"].items() if k != "turn_id"},
                logged,
            )

        p, _ = _participant("elenchus")
        base = _in_task(p)
        study = work(p, "/api/study/session/text", "/api/study/session/positum", base)
        u = _own()
        topic = get_registry().get_handle(base).state.to_dict()["name"]
        u.post("/api/sessions", json={"name": "mine", "topic": topic})
        own = work(u, "/api/dialectics/mine/text", "/api/dialectics/mine/positum", "mine")
        assert own == study
        assert len(own[0]) == 2 and "PREVIOUS DRAFT (as of your last turn)" in str(own[0][1])

    def test_begins_from_a_first_draft_under_the_studys_rule(self, llm):
        u = _own()
        sid = u.post("/api/sessions", json={"name": "mine"}).json()["session_id"]
        waiting = {"positum_done": False, "positum_min": {"words": 50, "sentences": 3}}
        assert u.get(f"/api/sessions/{sid}").json()["text"] == waiting
        assert u.put(f"/api/sessions/{sid}/text", json={"content": SHORT}).status_code == 200
        r = u.post(f"/api/sessions/{sid}/positum")
        assert r.status_code == 422 and r.json()["detail"]["positum_short"] is True

        u.put(f"/api/sessions/{sid}/text", json={"content": POSITUM})
        llm.fail_next = 1  # a failed call opened nothing: the button is still there
        assert u.post(f"/api/sessions/{sid}/positum").status_code >= 429
        assert u.get(f"/api/sessions/{sid}").json()["text"] == waiting
        r = u.post(f"/api/sessions/{sid}/positum")
        assert r.status_code == 200 and r.json()["text"]["positum_done"] is True
        assert r.json()["text_read"] == POSITUM and "session" not in r.json()

        again = u.post(f"/api/sessions/{sid}/positum")
        assert again.status_code == 409 and again.json()["detail"]["already_begun"] is True
        got = u.get(f"/api/sessions/{sid}/text").json()
        assert (got["content"], got["read_content"]) == (POSITUM, POSITUM)
        paste = {"events": [{"type": "paste", "length": 12, "text": "never this"}]}
        assert u.post(f"/api/sessions/{sid}/text/events", json=paste).json() == {"stored": 1}
        (event,) = study_text.list_editor_events(_bcon("mine"))
        assert event["payload"] == {"length": 12}

    def test_the_lists_count_the_tensions_waiting_their_turn(self, llm):
        """One is shown at a time; the working screen's own figure is all."""
        llm.next_acts = [{"type": "COMMIT", "proposition": c, "source": "text"} for c in "AB"]
        llm.next_tensions = [{"gamma": [c], "delta": ["C"], "reason": "r"} for c in "AB"]
        u = _own_begun(llm)
        for path in ("/api/sessions", "/api/dialectics"):
            (row,) = u.get(path).json()
            assert (row["commitments"], row["tensions"]) == (2, 2), path

    def test_one_that_began_as_a_conversation_stays_one(self, llm):
        """Those from before there was a text, and those opened through the API."""
        u = _own()
        assert u.post("/api/sessions", json={"name": "mine"}).status_code == 200
        r = u.post("/api/dialectics/mine/message", json={"message": "Tides follow the Moon."})
        assert r.status_code == 200, r.text
        content = llm.last_user_content()
        assert "DRAFT" not in content and 'RESPONDENT SAYS: "Tides follow the Moon."' in content
        (turn,) = list_turns(_bcon("mine"))
        assert turn["draft_snapshot_id"] is None
        assert "from_text" not in r.json() and "text_read" not in r.json()
        assert "text" not in integrity._content_metrics(get_registry(), "mine")["capture"]

        assert u.get("/api/dialectics/mine").json()["text"] is None
        for method, path, body in (
            ("GET", "text", None),
            ("PUT", "text", {"content": POSITUM}),
            ("POST", "positum", None),
        ):
            r = u.request(method, f"/api/dialectics/mine/{path}", json=body)
            assert r.status_code == 409 and r.json()["detail"]["conversation_only"] is True, path
        assert study_text.latest_snapshot(_bcon("mine")) is None

    def test_a_study_text_is_changed_in_its_session_only(self, llm):
        """The session's routes know its clock, its pause and its end."""
        p, base = _begun()
        assert p.get(f"/api/dialectics/{base}").json()["text"] is None
        for method, path, body in (
            ("GET", "text", None),
            ("PUT", "text", {"content": "Changed."}),
            ("POST", "text/events", {"events": []}),
            ("POST", "positum", None),
        ):
            r = p.request(method, f"/api/dialectics/{base}/{path}", json=body)
            assert r.status_code == 409 and r.json()["detail"]["study_record"] is True, path
        assert study_text.latest_snapshot(_bcon(base))["content"] == POSITUM

    def test_goes_wherever_the_dialectic_goes(self, llm, monkeypatch):
        u = _own_begun(llm)
        last = POSITUM + " Never sent."
        u.put("/api/dialectics/mine/text", json={"content": last})
        texts = []
        monkeypatch.setattr(pdf_report.FPDF, "multi_cell", lambda self, *a, **k: texts.append(k))
        monkeypatch.setattr(srv.opponent, "generate_summary", lambda *a, **k: "Summary.")
        assert u.get("/api/dialectics/mine/report.pdf").status_code == 200
        assert last in [k.get("text") for k in texts]

        records = io.BytesIO(u.get("/api/dialectics/mine/records").content)
        with tarfile.open(fileobj=records) as archive:
            (member,) = [m for m in archive.getnames() if m.endswith("/text_snapshots.json")]
            saved = json.load(archive.extractfile(member))
        assert [t["trigger"] for t in saved] == ["autosave", "positum", "autosave"]
        assert saved[-1]["content"] == last

        admin = _own("admin", "a@example.com")
        body = {
            "base_id": "mine",
            "category": "support_request",
            "reason": "Asked for help with it.",
        }
        r = admin.post("/api/admin/dialectics/view", json=body)
        assert r.status_code == 200, r.text
        assert r.json()["dialectic"]["text"] == last
