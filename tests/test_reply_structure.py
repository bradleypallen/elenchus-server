"""Whether the opponent's replies came back structured (`reply_structure.py`).

A reply in prose only records no claims and no tensions and shows the
respondent no tension: on that turn the Elenchus condition's treatment is
not delivered. Until 0.29.0 that was the norm at the third and fourth
turns. These tests hold the count to what happened — in the integrity
report, on the platform as the turn happens, on the roster's session row
and in its to-do list — and keep it from costing anyone their turn.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os

import pytest
from fastapi.testclient import TestClient

from elenchus import auth, integrity, reply_structure, turn_log
from elenchus import server as srv
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.dialectical_state import DialecticalState
from elenchus.llm_client import ChatCategory, ChatResult
from elenchus.server import app

from .model_fakes import FakeLLM

STUDY = "SHAPE"
CONFIG = {"topic_a_title": "Tides", "topic_b_title": "Clouds", "min_gap_hours": 0}
DRAFT = " ".join(["Tides are the rise and fall of the sea, caused by the moon."] * 6)
PRACTICE = "Clouds are water in the air. They float above the ground."
PROSE = "PROSE-PLEASE"


class _Model(FakeLLM):
    """Answers in prose only when the request carries `PROSE`."""

    def _respond(self, messages, system) -> ChatResult:
        user = messages[-1]["content"] if messages else ""
        if PROSE not in user:
            return super()._respond(messages, system)
        self.requests.append(user)
        return ChatResult(
            category=ChatCategory.SUCCESS,
            text="Interesting. Tell me more about why you think so.",
            attempts=1,
            latency_ms=7,
            prompt_tokens=20,
            completion_tokens=10,
            model=self.model,
            response_model=self.model,
        )


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "prose_only_turns",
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
    monkeypatch.setattr(srv.opponent, "_llm_client", _Model("claude-test-1"))
    monkeypatch.setattr(srv.opponent, "model", "claude-test-1")
    yield


def _con():
    return get_registry().platform_con()


def _client(kind: str) -> TestClient:
    actor_id = pdb.create_actor(
        _con(),
        kind=kind,
        email=f"{kind}-{os.urandom(3).hex()}@example.com",
        display_name=kind.title(),
        password_hash=auth.hash_password("pw"),
    )
    c = TestClient(app)
    c.cookies.set(auth.SESSION_COOKIE, auth.create_session(actor_id))
    return c


def _rows() -> list[tuple]:
    return (
        _con()
        .execute(
            "SELECT base_id, turn_id, turn_number, session_id FROM prose_only_turns "
            "ORDER BY base_id, turn_id"
        )
        .fetchall()
    )


def _elenchus_first(staff: TestClient) -> dict:
    """Enrol until someone's first session is in the Elenchus condition
    (a second session's link stays shut until the first is done)."""
    for n in range(8):
        r = staff.post(
            f"/api/admin/study/{STUDY}/participants", json={"display_name": f"Ada Lovelace {n}"}
        )
        row = r.json()
        first = min(row["sessions"], key=lambda s: s["period"])
        if first["condition"] == "elenchus":
            return {**row, "first": first}
    raise AssertionError("no participant with the Elenchus condition first")


def _session_row(staff: TestClient, code: str) -> dict:
    roster = staff.get(f"/api/admin/study/{STUDY}/participants").json()
    (row,) = [p for p in roster["participants"] if p["participant_code"] == code]
    return min(row["sessions"], key=lambda s: s["period"])


def _todo(staff: TestClient) -> list[dict]:
    return staff.get(f"/api/admin/study/{STUDY}/participants").json()["todo"]


class TestTheCount:
    def _state(self, strategies: list[str]) -> DialecticalState:
        state = DialecticalState.in_memory("Kinds of tides")
        for n, strategy in enumerate(strategies, 1):
            turn_log.record_turn(
                state.base.con,
                mode="elenchus",
                user_message=f"turn {n}",
                raw_text="x",
                parse_strategy=strategy,
            )
        return state

    def test_each_kind_is_counted_with_its_turn_numbers(self):
        state = self._state(
            ["direct", "direct", "plain_text_fallback", "brace_walk", "json_repair",
             "plain_text_fallback", "direct"]
        )  # fmt: skip
        assert reply_structure.summary(state.base.con) == {
            "turns": 7,
            "structured": 3,
            "recovered": 2,
            "prose_only": 2,
            "recovered_at": [4, 5],
            "prose_only_at": [3, 6],
        }

    def test_failed_calls_and_the_baseline_are_not_turns_here(self):
        state = self._state(["direct", "plain_text_fallback"])
        con = state.base.con
        turn_log.record_turn(con, mode="elenchus", outcome="llm_error", user_message="lost")
        turn_log.record_turn(
            con, mode="baseline", user_message="b", raw_text="b", parse_strategy="plain"
        )
        summary = reply_structure.summary(con)
        assert (summary["turns"], summary["prose_only_at"]) == (2, [2])

    def test_the_integrity_report_carries_it_and_recovered_means_recovered(self):
        state = self._state(["direct", "plain_text_fallback", "brace_walk"])
        capture = integrity._content_metrics_from(state.base.con, "x")["capture"]
        assert capture["opponent_replies"]["prose_only_at"] == [2]
        assert capture["recovered_parses"] == 1  # brace_walk; until 0.29.0 the prose-only too


class TestNotedAsItHappens:
    def test_an_ordinary_dialectic(self, caplog):
        me = _client("user")
        assert me.post("/api/dialectics", json={"name": "tides"}).status_code == 200
        (base_id,) = [d["name"] for d in me.get("/api/dialectics").json()]
        me.post(f"/api/dialectics/{base_id}/message", json={"message": "The moon pulls."})
        with caplog.at_level(logging.WARNING, logger="elenchus.server"):
            r = me.post(f"/api/dialectics/{base_id}/message", json={"message": PROSE})
        assert r.status_code == 200 and r.json()["response"].startswith("Interesting")
        assert _rows() == [(base_id, 2, 2, None)]
        assert "came back as prose only" in caplog.text and PROSE not in caplog.text
        me.post(f"/api/dialectics/{base_id}/message", json={"message": "And the sun."})
        assert len(_rows()) == 1

    def test_a_fault_in_noting_it_costs_nobody_their_turn(self, monkeypatch, caplog):
        me = _client("user")
        me.post("/api/dialectics", json={"name": "tides"})
        (base_id,) = [d["name"] for d in me.get("/api/dialectics").json()]

        def _broken(*a, **k):
            raise RuntimeError("the platform is having a bad day")

        monkeypatch.setattr(reply_structure, "turn_number", _broken)
        with caplog.at_level(logging.ERROR, logger="elenchus.server"):
            r = me.post(f"/api/dialectics/{base_id}/message", json={"message": PROSE})
        assert r.status_code == 200 and _rows() == []
        assert "Could not note the prose-only turn" in caplog.text

    def test_noting_twice_writes_once_and_never_raises(self):
        con = _con()
        kw = {"base_id": "b", "turn_id": 4, "turn_number": 3, "session_id": None}
        assert reply_structure.note(con, **kw) and reply_structure.note(con, **kw)
        assert _rows() == [("b", 4, 3, None)]
        assert reply_structure.note(object(), **kw) is False


class TestTheRosterAndTheToDoList:
    def test_the_session_row_and_one_item_naming_the_turns(self):
        staff = _client("researcher")
        assert staff.put(f"/api/admin/study/{STUDY}/config", json=CONFIG).status_code == 200
        row = _elenchus_first(staff)
        code = row["participant_code"]
        p = TestClient(app)
        assert p.post(f"/api/study/{row['first']['token']}").status_code == 200
        p.post("/api/study/session/begin-tutorial")
        # A prose-only turn in the practice is not the task's.
        p.put("/api/study/session/text", json={"content": f"{PRACTICE} {PROSE}."})
        assert p.post("/api/study/session/positum").status_code == 200
        base = p.post("/api/study/session/begin-task").json()["task_base_id"]
        p.put("/api/study/session/text", json={"content": DRAFT})
        assert p.post("/api/study/session/positum").status_code == 200
        for message in ("The moon pulls the sea.", PROSE, PROSE, "And the sun."):
            r = p.post(f"/api/dialectics/{base}/message", json={"message": message})
            assert r.status_code == 200
        assert len(_rows()) == 3  # one in the practice, two in the task
        assert _session_row(staff, code)["prose_only_turns"] == [3, 4]
        (item,) = [t for t in _todo(staff) if "prose only" in t["text"]]
        assert item["who"] == "you" and item["participant_code"] == code
        assert item["text"].startswith(f"{code} session 1: the AI answered turns 3, 4 in prose")
        assert not item["urgent"]

    def test_a_session_with_none_has_no_item(self):
        staff = _client("researcher")
        staff.put(f"/api/admin/study/{STUDY}/config", json=CONFIG)
        row = _elenchus_first(staff)
        p = TestClient(app)
        p.post(f"/api/study/{row['first']['token']}")
        p.post("/api/study/session/begin-tutorial")
        base = p.post("/api/study/session/begin-task").json()["task_base_id"]
        p.put("/api/study/session/text", json={"content": DRAFT})
        p.post("/api/study/session/positum")
        p.post(f"/api/dialectics/{base}/message", json={"message": "The moon pulls."})
        assert _session_row(staff, row["participant_code"])["prose_only_turns"] == []
        assert not [t for t in _todo(staff) if "prose only" in t["text"]]

    def test_the_item_carries_the_code_and_never_the_name(self):
        staff = _client("researcher")
        staff.put(f"/api/admin/study/{STUDY}/config", json=CONFIG)
        row = _elenchus_first(staff)
        p = TestClient(app)
        p.post(f"/api/study/{row['first']['token']}")
        p.post("/api/study/session/begin-tutorial")
        base = p.post("/api/study/session/begin-task").json()["task_base_id"]
        p.put("/api/study/session/text", json={"content": DRAFT})
        p.post("/api/study/session/positum")
        p.post(f"/api/dialectics/{base}/message", json={"message": PROSE})
        (item,) = [t for t in _todo(staff) if "prose only" in t["text"]]
        assert json.dumps(item).count(row["display_name"]) == 0
