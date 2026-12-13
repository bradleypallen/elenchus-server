"""The roster's to-do list (`server._study_todo`).

The study's design constraint is that running it should ask no more of
the administrator than it must. So what is waiting — and on whom — is
listed at the top of the roster, instead of being left to be found row
by row.
"""

from __future__ import annotations

import contextlib
import json
import os

import pytest
from fastapi.testclient import TestClient

from elenchus import auth, reply_structure
from elenchus import server as srv
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

from .model_fakes import FakeLLM

CONFIG = {"topic_a_title": "A", "topic_b_title": "B", "min_gap_hours": 0, "task_minutes": 20}
MODEL = "claude-test-1"
FORM = json.dumps(
    {
        "version": "1",
        "date": "2026-12-11",
        "title": "A form",
        "sections": [
            {"statements": [{"key": "a", "required": True, "text": "I agree to take part."}]}
        ],
        "researcher_statement": "I have informed the participant.",
    }
)
PROBE = json.dumps(
    {
        "name": "Two sets",
        "baseline_runs": 2,
        "items": [
            {"key": "one", "topic": "T", "commitments": ["A sentence."], "expect_tension": True},
            {"key": "two", "topic": "T", "commitments": ["Another."], "expect_tension": False},
        ],
    }
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "prose_only_turns",
            "session_clock_adjustments",
            "session_log_entries",
            "session_deviations",
            "audit_log",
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
    monkeypatch.setattr(srv.opponent, "_llm_client", FakeLLM(MODEL))
    monkeypatch.setattr(srv.opponent, "model", MODEL)
    yield


def _con():
    return get_registry().platform_con()


def _staff() -> TestClient:
    actor_id = pdb.create_actor(
        _con(),
        kind="researcher",
        email=f"r-{os.urandom(3).hex()}@example.com",
        display_name="Steve",
        password_hash=auth.hash_password("pw"),
    )
    c = TestClient(app)
    c.cookies.set(auth.SESSION_COOKIE, auth.create_session(actor_id))
    assert c.put("/api/admin/study/TODO/config", json=CONFIG).status_code == 200
    return c


def _todo(staff: TestClient) -> list[dict]:
    return staff.get("/api/admin/study/TODO/participants").json()["todo"]


def _texts(staff: TestClient, who: str | None = None) -> list[str]:
    return [t["text"] for t in _todo(staff) if who is None or t["who"] == who]


def _enrol(staff: TestClient, name: str = "Ada") -> dict:
    r = staff.post("/api/admin/study/TODO/participants", json={"display_name": name})
    assert r.status_code == 200, r.text
    return r.json()


class TestWhatIsWaitingAndOnWhom:
    def test_a_study_with_nothing_waiting_has_an_empty_list(self):
        staff = _staff()
        assert _todo(staff) == []
        _enrol(staff)
        assert _todo(staff) == []  # no form, no model, no session yet: nothing to do

    def test_consent_is_waiting_on_the_participant_and_then_on_you(self):
        staff = _staff()
        staff.post("/api/admin/study/TODO/allocation-seed", json={"seed": "s", "planned_n": 8})
        staff.post("/api/admin/study/TODO/consent/form", json={"content": FORM})
        row = _enrol(staff)
        (item,) = _todo(staff)
        assert item["who"] == "participant" and item["participant_code"] == "P01"
        assert "has not completed the consent form" in item["text"]
        TestClient(app).post(
            f"/api/consent/{row['consent']['token']}",
            json={"answers": {"a": True}, "typed_name": "Ada Lovelace"},
        )
        assert _texts(staff, "you") == ["P01: schedule session 1 when a date is agreed."]
        staff.post(f"/api/admin/study/TODO/participants/{row['id']}/schedule")
        assert _texts(staff, "you") == [
            "P01: make the researcher's statement on their consent form."
        ]
        staff.post(f"/api/admin/study/TODO/participants/{row['id']}/consent/researcher-statement")
        assert _todo(staff) == []

    def test_a_session_that_has_ended_wants_its_log(self):
        staff = _staff()
        row = _enrol(staff)
        p = TestClient(app)
        p.post(f"/api/study/{row['sessions'][0]['token']}")
        p.post("/api/study/session/begin-tutorial")
        s = p.post("/api/study/session/begin-task").json()
        assert _todo(staff) == []  # under way: nothing to do but be there
        staff.post(f"/api/admin/study/sessions/{s['id']}/clock/pause", json={})
        (item,) = _todo(staff)
        assert item["urgent"] is True and "the clock is paused" in item["text"]
        staff.post(f"/api/admin/study/sessions/{s['id']}/clock/resume")
        p.put("/api/study/session/text", json={"content": "x", "trigger": "autosave"})
        p.post("/api/study/session/finish", json={"content": "Done."})
        assert _texts(staff) == ["P01 session 1: fill in the session log."]
        staff.post(f"/api/admin/study/sessions/{s['id']}/log", json={"consent_confirmed": True})
        assert _todo(staff) == []

    def test_a_task_turn_answered_in_prose_only_is_named(self):
        """The opponent's reply came back without its structure: that turn
        recorded no claims and no tensions (reply_structure.py)."""
        staff = _staff()
        row = _enrol(staff)
        p = TestClient(app)
        p.post(f"/api/study/{row['sessions'][0]['token']}")
        p.post("/api/study/session/begin-tutorial")
        s = p.post("/api/study/session/begin-task").json()
        assert _todo(staff) == []
        with get_registry().platform_lock:
            reply_structure.note(
                _con(), base_id=s["task_base_id"], turn_id=7, turn_number=3, session_id=s["id"]
            )
        (item,) = _todo(staff)
        assert item["who"] == "you" and item["participant_code"] == "P01"
        assert item["text"] == (
            "P01 session 1: the AI answered turn 3 in prose only, without its structured "
            "reply, so no claims or tensions were recorded there — tell the study lead."
        )

    def test_the_model_and_the_probe(self, monkeypatch):
        staff = _staff()
        staff.put("/api/admin/study/TODO/model", json={"model": MODEL})
        staff.post("/api/admin/study/TODO/probe/set", json={"content": PROBE})
        (item,) = _todo(staff)
        assert item["who"] == "you" and "baseline has 0 of 2 runs" in item["text"]
        staff.post("/api/admin/study/TODO/probe/runs", json={"purpose": "baseline", "count": 2})
        assert _todo(staff) == []
        # The block's run is made by the platform at enrolment: nothing to do.
        _enrol(staff)
        assert _todo(staff) == []
        # The application set to another model is the first thing on the list.
        monkeypatch.setattr(srv.opponent, "model", "claude-other-9")
        _enrol(staff, "Grace")
        first = _todo(staff)[0]
        assert first["urgent"] is True and "designated model is not active" in first["text"]

    def test_a_block_with_no_run_says_so_once_and_urgently(self, monkeypatch):
        staff = _staff()
        staff.put("/api/admin/study/TODO/model", json={"model": MODEL})
        staff.post("/api/admin/study/TODO/probe/set", json={"content": PROBE})
        staff.post("/api/admin/study/TODO/probe/runs", json={"purpose": "baseline", "count": 2})
        monkeypatch.setattr(srv.opponent, "model", "claude-other-9")
        _enrol(staff, "A")
        _enrol(staff, "B")  # both in block 1, which could not have its run
        monkeypatch.setattr(srv.opponent, "model", MODEL)
        blocks = [t for t in _todo(staff) if t["text"].startswith("Block 1")]
        assert len(blocks) == 1 and blocks[0]["urgent"] is True
        assert "Run before block" in blocks[0]["text"] and "postpone" in blocks[0]["text"]

    def test_urgent_things_come_first_and_the_participants_last(self):
        staff = _staff()
        staff.post("/api/admin/study/TODO/consent/form", json={"content": FORM})
        waiting = _enrol(staff, "Waiting")
        ready = _enrol(staff, "Ready")
        TestClient(app).post(
            f"/api/consent/{ready['consent']['token']}",
            json={"answers": {"a": True}, "typed_name": "Ready Person"},
        )
        p = TestClient(app)
        p.post(f"/api/study/{ready['sessions'][0]['token']}")
        p.post("/api/study/session/begin-tutorial")
        s = p.post("/api/study/session/begin-task").json()
        staff.post(f"/api/admin/study/sessions/{s['id']}/clock/pause", json={})
        todo = _todo(staff)
        assert [t["who"] for t in todo] == ["you", "you", "participant"]
        assert todo[0]["urgent"] is True and "paused" in todo[0]["text"]
        assert "researcher's statement" in todo[1]["text"]
        assert todo[2]["participant_code"] == waiting["participant_code"]

    def test_consent_is_not_chased_for_someone_whose_sessions_are_over(self):
        """A form uploaded after someone finished gates nothing of theirs:
        there is nothing left for it to open."""
        staff = _staff()
        row = _enrol(staff)
        for planned in row["sessions"]:
            p = TestClient(app)
            p.post(f"/api/study/{planned['token']}")
            p.post("/api/study/session/begin-tutorial")
            s = p.post("/api/study/session/begin-task").json()
            p.post("/api/study/session/finish", json={"content": "Done."})
            for state in ("surveyed", "complete"):
                p.post("/api/study/session/advance", json={"to_state": state})
            staff.post(
                f"/api/admin/study/sessions/{s['id']}/log", json={"consent_confirmed": True}
            )
        staff.post("/api/admin/study/TODO/consent/form", json={"content": FORM})
        assert _todo(staff) == []
        _enrol(staff, "Newcomer")  # someone with sessions still to do is chased
        assert [t["participant_code"] for t in _todo(staff)] == ["P02"]

    def test_it_never_names_anyone(self):
        staff = _staff()
        staff.post("/api/admin/study/TODO/consent/form", json={"content": FORM})
        _enrol(staff, "Ada Wilhelmina Lovelace")
        assert "Lovelace" not in json.dumps(_todo(staff))
