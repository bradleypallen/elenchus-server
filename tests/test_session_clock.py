"""The task clock can be paused, and time lost can be given back
(session_clock.py, platform migration 0030).

What the session protocol asks: "Participant wants to pause — pause the
clock; resume when they are ready; log the length of the pause", and
after a technical failure or interruption that cost less than half the
session, "continue and extend by the time lost", logged as a deviation
with its length and cause. The clock is the database's, so the tests
backdate the moment the session entered `active`, and backdate a pause
to give it a length.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import tarfile

import pytest
from fastapi.testclient import TestClient

from elenchus import auth, session_clock, study_export, study_text
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

CONFIG = {"topic_a_title": "A", "topic_b_title": "B", "min_gap_hours": 0, "task_minutes": 20}


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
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
    yield


def _con():
    return get_registry().platform_con()


def _as(kind: str, name: str | None = None) -> tuple[TestClient, int]:
    actor_id = pdb.create_actor(
        _con(),
        kind=kind,
        email=f"{kind}-{os.urandom(3).hex()}@example.com",
        display_name=name or kind.title(),
        password_hash=auth.hash_password("pw"),
    )
    c = TestClient(app)
    c.cookies.set(auth.SESSION_COOKIE, auth.create_session(actor_id))
    return c, actor_id


def _at_task(staff: TestClient, study: str = "CLK", **config) -> tuple[TestClient, dict, dict]:
    """An enrolled participant on the main task: (their client, their
    session as the page has it, their roster row)."""
    r = staff.put(f"/api/admin/study/{study}/config", json={**CONFIG, **config})
    assert r.status_code == 200, r.text
    r = staff.post(f"/api/admin/study/{study}/participants", json={"display_name": "Ada Lovelace"})
    assert r.status_code == 200, r.text
    row = r.json()
    p = TestClient(app)
    assert p.post(f"/api/study/{row['sessions'][0]['token']}").status_code == 200
    assert p.post("/api/study/session/begin-tutorial").status_code == 200
    r = p.post("/api/study/session/begin-task")
    assert r.status_code == 200, r.text
    return p, r.json(), row


def _backdate(session_id: int, minutes: int) -> None:
    """Pretend the session entered its current state `minutes` ago."""
    with get_registry().platform_lock:
        _con().execute(
            "UPDATE sessions SET state_changed_at = state_changed_at - INTERVAL (?) MINUTE "
            "WHERE id = ?",
            [minutes, session_id],
        )


def _backdate_pause(session_id: int, minutes: int) -> None:
    """Pretend the pause in force began `minutes` ago."""
    with get_registry().platform_lock:
        _con().execute(
            "UPDATE session_clock_adjustments SET started_at_utc = started_at_utc "
            "- INTERVAL (?) MINUTE WHERE session_id = ? AND ended_at_utc IS NULL",
            [minutes, session_id],
        )


def _url(session_id: int, act: str) -> str:
    return f"/api/admin/study/sessions/{session_id}/clock/{act}"


def _roster_session(staff: TestClient, study: str = "CLK") -> dict:
    return staff.get(f"/api/admin/study/{study}/participants").json()["participants"][0][
        "sessions"
    ][0]


def _near(value: int, target: int, slack: int = 3) -> bool:
    return target - slack <= value <= target + slack


# ─── Pausing ─────────────────────────────────────────────────────────


class TestPausing:
    def test_a_pause_stops_the_clock_and_resuming_starts_it(self):
        staff, _ = _as("researcher")
        p, s, _row = _at_task(staff)
        _backdate(s["id"], 5)
        r = staff.post(_url(s["id"], "pause"), json={})
        assert r.status_code == 200, r.text
        assert r.json()["clock"]["paused"] is True
        page = p.get("/api/study/session").json()
        assert page["paused"] is True and _near(page["state_elapsed_seconds"], 300)

        # Three minutes go by on the wall; none on the task.
        _backdate(s["id"], 3)
        _backdate_pause(s["id"], 3)
        page = p.get("/api/study/session").json()
        assert page["paused"] is True and _near(page["state_elapsed_seconds"], 300)

        r = staff.post(_url(s["id"], "resume"))
        assert r.status_code == 200, r.text
        view = r.json()
        assert view["clock"]["paused"] is False
        (pause,) = view["adjustments"]
        assert pause["kind"] == "pause" and pause["running"] is False
        assert _near(pause["seconds"], 180) and pause["ended_at_utc"].endswith("Z")
        page = p.get("/api/study/session").json()
        assert page["paused"] is False and _near(page["state_elapsed_seconds"], 300)
        assert _near(page["paused_seconds"], 180)

    def test_the_time_is_never_up_while_paused(self):
        """A pause outlasting the task length ends nothing — and a clock
        already past its limit can still be stopped."""
        staff, _ = _as("researcher")
        p, s, _row = _at_task(staff)
        assert staff.post(_url(s["id"], "pause"), json={}).status_code == 200
        _backdate(s["id"], 45)
        _backdate_pause(s["id"], 45)
        assert p.get("/api/study/session").json()["state"] == "active"
        assert staff.post(_url(s["id"], "resume")).status_code == 200
        page = p.get("/api/study/session").json()
        assert page["state"] == "active" and page["state_elapsed_seconds"] < 30

    def test_while_paused_the_task_takes_no_turn_and_cannot_be_finished(self):
        staff, _ = _as("researcher")
        p, s, _row = _at_task(staff)
        p.put("/api/study/session/text", json={"content": "Tides rise.", "trigger": "autosave"})
        assert staff.post(_url(s["id"], "pause"), json={}).status_code == 200
        base = s["base_id"]
        for path, body in (
            (f"/api/dialectics/{base}/message", {"message": "hello"}),
            (f"/api/dialectics/{base}/retract", {"proposition": "x"}),
            (f"/api/dialectics/{base}/tensions/1", {"action": "accept"}),
            ("/api/study/session/positum", None),
            ("/api/study/session/finish", {"content": "Tides rise."}),
        ):
            r = p.post(path, **({"json": body} if body else {}))
            assert r.status_code == 409, (path, r.text)
            detail = r.json()["detail"]
            assert detail["task_paused"] is True and "paused" in detail["user_message"]
        assert p.get("/api/study/session").json()["state"] == "active"
        assert pdb.find_study_text_for_session(_con(), s["id"]) is None

        assert staff.post(_url(s["id"], "resume")).status_code == 200
        r = p.post("/api/study/session/finish", json={"content": "Tides rise."})
        assert r.status_code == 200 and r.json()["state"] == "post_session"

    def test_a_draft_on_its_way_is_still_saved(self):
        """The page locks the editor when it learns of the pause; what was
        typed before that is not thrown away."""
        staff, _ = _as("researcher")
        p, s, _row = _at_task(staff)
        assert staff.post(_url(s["id"], "pause"), json={}).status_code == 200
        r = p.put(
            "/api/study/session/text", json={"content": "Typed just before.", "trigger": "blur"}
        )
        assert r.status_code == 200
        snaps = study_text.list_snapshots(get_registry().get(s["base_id"]).base.con)
        assert snaps[-1]["content"] == "Typed just before."

    def test_the_submitted_text_carries_time_on_the_task(self):
        staff, _ = _as("researcher")
        p, s, _row = _at_task(staff)
        _backdate(s["id"], 4)
        assert staff.post(_url(s["id"], "pause"), json={}).status_code == 200
        _backdate(s["id"], 6)
        _backdate_pause(s["id"], 6)
        assert staff.post(_url(s["id"], "resume")).status_code == 200
        r = p.post("/api/study/session/finish", json={"content": "Done."})
        assert r.status_code == 200
        text = pdb.find_study_text_for_session(_con(), s["id"])
        assert _near(text["active_elapsed_seconds"], 240)

    def test_only_one_pause_at_a_time_and_only_a_pause_resumes(self):
        staff, _ = _as("researcher")
        _p, s, _row = _at_task(staff)
        r = staff.post(_url(s["id"], "resume"))
        assert r.status_code == 409 and r.json()["detail"]["status"] == "not_paused"
        assert staff.post(_url(s["id"], "pause"), json={"reason": "phone call"}).status_code == 200
        r = staff.post(_url(s["id"], "pause"), json={})
        assert r.status_code == 409 and r.json()["detail"]["status"] == "already_paused"
        (row,) = session_clock.list_for_session(_con(), s["id"])
        assert row["reason"] == "phone call" and row["ended_at_utc"] is None

    def test_there_is_a_clock_only_during_the_main_task(self):
        staff, _ = _as("researcher")
        assert staff.put("/api/admin/study/CLK/config", json=CONFIG).status_code == 200
        row = staff.post(
            "/api/admin/study/CLK/participants", json={"display_name": "Ada Lovelace"}
        ).json()
        p = TestClient(app)
        p.post(f"/api/study/{row['sessions'][0]['token']}")
        sid = p.get("/api/study/session").json()["id"]
        r = staff.post(_url(sid, "pause"), json={})
        assert r.status_code == 409 and "hasn't started" in r.json()["detail"]["user_message"]
        p.post("/api/study/session/begin-tutorial")
        assert staff.post(_url(sid, "pause"), json={}).status_code == 409
        p.post("/api/study/session/begin-task")
        p.put("/api/study/session/text", json={"content": "x", "trigger": "autosave"})
        assert p.post("/api/study/session/finish", json={"content": "Done."}).status_code == 200
        r = staff.post(_url(sid, "pause"), json={})
        assert r.status_code == 409 and "is over" in r.json()["detail"]["user_message"]
        r = staff.post(_url(sid, "give-back"), json={"minutes": 2, "reason": "The wifi dropped."})
        assert r.status_code == 409
        assert session_clock.list_for_session(_con(), sid) == []

    def test_a_session_closed_while_paused_ends_the_pause(self):
        staff, _ = _as("researcher")
        _p, s, _row = _at_task(staff)
        assert staff.post(_url(s["id"], "pause"), json={}).status_code == 200
        _backdate_pause(s["id"], 2)
        r = staff.post(f"/api/admin/study/sessions/{s['id']}/interrupt")
        assert r.status_code == 200
        (row,) = session_clock.list_for_session(_con(), s["id"])
        assert row["ended_at_utc"] is not None and _near(row["seconds"], 120)
        (deviation,) = pdb.list_session_deviations(_con(), session_id=s["id"])
        assert deviation["kind"] == "interruption" and "the clock was paused" in deviation["note"]

    def test_it_is_logged(self, caplog):
        staff, staff_id = _as("researcher")
        _p, s, _row = _at_task(staff)
        with caplog.at_level(logging.INFO, logger="elenchus.session_clock"):
            staff.post(_url(s["id"], "pause"), json={"reason": "a break"})
            staff.post(_url(s["id"], "resume"))
        assert f"Task clock paused: session={s['id']}" in caplog.text
        assert "pause ended (resumed)" in caplog.text and f"by actor={staff_id}" in caplog.text


# ─── Time given back ─────────────────────────────────────────────────


class TestTimeGivenBack:
    def test_the_clock_goes_back_and_a_deviation_is_logged(self):
        staff, staff_id = _as("researcher")
        p, s, _row = _at_task(staff)
        _backdate(s["id"], 12)
        r = staff.post(
            _url(s["id"], "give-back"),
            json={
                "minutes": 7,
                "reason": "The wifi dropped at the venue.",
                "kind": "interruption",
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["clock"]["time_given_back_seconds"] == 420
        page = p.get("/api/study/session").json()
        assert _near(page["state_elapsed_seconds"], 300)
        assert page["time_given_back_seconds"] == 420

        (deviation,) = pdb.list_session_deviations(_con(), session_id=s["id"])
        assert deviation["kind"] == "interruption" and deviation["minutes"] == 7
        assert "The wifi dropped at the venue." in deviation["note"]
        assert deviation["logged_by"] == staff_id
        (row,) = session_clock.list_for_session(_con(), s["id"])
        assert row["kind"] == "time_lost" and row["seconds"] == 420
        assert row["deviation_id"] == deviation["id"]

    def test_it_puts_off_the_hard_stop_by_that_much(self):
        staff, _ = _as("researcher")
        p, s, _row = _at_task(staff)
        _backdate(s["id"], 19)
        assert (
            staff.post(
                _url(s["id"], "give-back"),
                json={"minutes": 5, "reason": "The model was unreachable."},
            ).status_code
            == 200
        )
        _backdate(s["id"], 4)  # 23 minutes by the wall, 18 on the task
        assert p.get("/api/study/session").json()["state"] == "active"
        _backdate(s["id"], 3)  # 26 by the wall, 21 on the task
        body = p.get("/api/study/session").json()
        assert body["state"] == "post_session" and body["timed_out"] is True

    def test_a_session_already_past_its_limit_can_be_rescued_before_its_page_asks(self):
        """The failure took the participant past the bell while they were
        offline: stop the clock, give the time back, resume."""
        staff, _ = _as("researcher")
        p, s, _row = _at_task(staff)
        p.put("/api/study/session/text", json={"content": "So far.", "trigger": "autosave"})
        _backdate(s["id"], 24)
        assert staff.post(_url(s["id"], "pause"), json={}).status_code == 200
        r = staff.post(
            _url(s["id"], "give-back"), json={"minutes": 8, "reason": "Their laptop crashed."}
        )
        assert r.status_code == 200, r.text
        assert staff.post(_url(s["id"], "resume")).status_code == 200
        page = p.get("/api/study/session").json()
        assert page["state"] == "active" and _near(page["state_elapsed_seconds"], 16 * 60)

    def test_less_than_half_the_session_in_all(self):
        staff, _ = _as("researcher")
        _p, s, _row = _at_task(staff)  # a 20-minute task: under 10 minutes in all
        _backdate(s["id"], 15)
        cause = "The model was unreachable."
        r = staff.post(_url(s["id"], "give-back"), json={"minutes": 10, "reason": cause})
        assert r.status_code == 422
        message = r.json()["detail"]["user_message"]
        assert "less than half" in message and "at most 9 more minutes" in message
        assert "interrupted" in message
        r = staff.post(_url(s["id"], "give-back"), json={"minutes": 6, "reason": cause})
        assert r.status_code == 200
        r = staff.post(_url(s["id"], "give-back"), json={"minutes": 4, "reason": cause})
        assert (
            r.status_code == 422 and "at most 3 more minutes" in r.json()["detail"]["user_message"]
        )
        assert (
            staff.post(
                _url(s["id"], "give-back"), json={"minutes": 3, "reason": cause}
            ).status_code
            == 200
        )
        r = staff.post(_url(s["id"], "give-back"), json={"minutes": 1, "reason": cause})
        assert r.status_code == 422 and "at most" not in r.json()["detail"]["user_message"]
        assert len(pdb.list_session_deviations(_con(), session_id=s["id"])) == 2

    def test_no_more_than_has_passed_on_the_clock(self):
        """Time lost is part of the time that has passed: a figure larger
        than the clock is a slip of the keyboard, not a loss."""
        staff, _ = _as("researcher")
        p, s, _row = _at_task(staff)
        _backdate(s["id"], 3)
        url = _url(s["id"], "give-back")
        r = staff.post(url, json={"minutes": 7, "reason": "The wifi dropped."})
        assert r.status_code == 422
        assert "Only 3 minutes have passed" in r.json()["detail"]["user_message"]
        assert session_clock.list_for_session(_con(), s["id"]) == []
        assert (
            staff.post(url, json={"minutes": 3, "reason": "The wifi dropped."}).status_code == 200
        )
        assert p.get("/api/study/session").json()["state_elapsed_seconds"] < 10
        # Paused time is not on the clock either.
        r = staff.post(url, json={"minutes": 1, "reason": "The wifi dropped."})
        assert r.status_code == 422
        assert "Only 0 minutes have passed" in r.json()["detail"]["user_message"]

    def test_it_needs_a_cause_whole_minutes_and_a_kind(self):
        staff, _ = _as("researcher")
        _p, s, _row = _at_task(staff)
        url = _url(s["id"], "give-back")
        r = staff.post(url, json={"minutes": 3, "reason": "wifi"})
        assert r.status_code == 422 and "what happened" in r.json()["detail"]["user_message"]
        r = staff.post(url, json={"minutes": 0, "reason": "The wifi dropped."})
        assert r.status_code == 422 and "at least 1" in r.json()["detail"]["user_message"]
        r = staff.post(
            url, json={"minutes": 3, "reason": "The wifi dropped.", "kind": "ended_early"}
        )
        assert r.status_code == 422
        assert session_clock.list_for_session(_con(), s["id"]) == []
        assert pdb.list_session_deviations(_con(), session_id=s["id"]) == []

    def test_no_deviation_no_time(self, monkeypatch):
        """One act: if the deviation cannot be written, nothing is given back."""
        staff, staff_id = _as("researcher")
        _p, s, _row = _at_task(staff)
        _backdate(s["id"], 5)

        def boom(*a, **k):
            raise RuntimeError("no deviation today")

        monkeypatch.setattr(pdb, "create_session_deviation", boom)
        with get_registry().platform_lock, pytest.raises(RuntimeError):
            session_clock.give_back(
                _con(),
                session_id=s["id"],
                actor_id=staff_id,
                minutes=3,
                reason="The wifi dropped.",
                task_seconds=1200,
            )
        assert session_clock.list_for_session(_con(), s["id"]) == []


# ─── What the pages are told ─────────────────────────────────────────


class TestWhatThePagesAreTold:
    def test_the_participants_clock_route_reads_and_ends_nothing(self):
        staff, _ = _as("researcher")
        p, s, _row = _at_task(staff)
        clock = p.get("/api/study/session/clock").json()
        assert clock["id"] == s["id"] and clock["state"] == "active"
        assert clock["paused"] is False and clock["time_given_back_seconds"] == 0
        assert set(clock) == {
            "id",
            "state",
            "state_elapsed_seconds",
            "paused",
            "paused_seconds",
            "time_given_back_seconds",
        }
        # Overdue: the clock route says so and leaves the ending to the session route.
        _backdate(s["id"], 21)
        clock = p.get("/api/study/session/clock").json()
        assert clock["state"] == "active" and clock["state_elapsed_seconds"] >= 1200
        assert pdb.find_study_text_for_session(_con(), s["id"]) is None
        assert p.get("/api/study/session").json()["state"] == "post_session"
        after = p.get("/api/study/session/clock").json()
        assert after["state"] == "post_session" and after["paused"] is False

    def test_the_participant_is_not_told_the_administrators_notes(self):
        staff, _ = _as("researcher")
        p, s, _row = _at_task(staff)
        staff.post(_url(s["id"], "pause"), json={"reason": "participant took a phone call"})
        for path in ("/api/study/session", "/api/study/session/clock"):
            assert "phone call" not in p.get(path).text

    def test_no_clock_without_a_session(self):
        user, _ = _as("user")
        assert user.get("/api/study/session/clock").status_code == 404
        assert TestClient(app).get("/api/study/session/clock").status_code == 401

    def test_the_roster_shows_the_clock_and_what_was_taken_off_it(self):
        staff, _ = _as("researcher", "Steve")
        _p, s, _row = _at_task(staff)
        _backdate(s["id"], 6)
        staff.post(_url(s["id"], "pause"), json={"reason": "a break"})
        _backdate_pause(s["id"], 1)
        se = _roster_session(staff)
        assert se["clock"]["paused"] is True and se["clock"]["task_seconds"] == 1200
        (running,) = se["adjustments"]
        assert running["running"] is True and _near(running["seconds"], 60)
        assert running["started_by"] == "Steve" and running["reason"] == "a break"
        staff.post(_url(s["id"], "resume"))
        staff.post(
            _url(s["id"], "give-back"), json={"minutes": 2, "reason": "The page froze twice."}
        )
        se = _roster_session(staff)
        assert se["clock"]["paused"] is False
        assert [a["kind"] for a in se["adjustments"]] == ["pause", "time_lost"]
        assert se["adjustments"][0]["ended_by"] == "Steve"
        assert [d["kind"] for d in se["deviations"]] == ["technical_failure"]

    def test_a_session_not_on_the_task_has_no_clock_on_the_roster(self):
        staff, _ = _as("researcher")
        p, s, _row = _at_task(staff)
        p.put("/api/study/session/text", json={"content": "x", "trigger": "autosave"})
        p.post("/api/study/session/finish", json={"content": "Done."})
        se = _roster_session(staff)
        assert se["clock"] is None and se["adjustments"] == [] and se["log"] is None


# ─── Who may touch a clock ───────────────────────────────────────────


class TestWhoMayTouchAClock:
    def test_staff_only(self):
        staff, _ = _as("admin")
        p, s, _row = _at_task(staff)
        attempts = [
            ("pause", {}),
            ("resume", None),
            ("give-back", {"minutes": 2, "reason": "The wifi dropped."}),
        ]
        anon = TestClient(app)
        for act, body in attempts:
            r = anon.post(_url(s["id"], act), **({"json": body} if body is not None else {}))
            assert r.status_code == 401, act
        clients = [_as("judge")[0], _as("user")[0], p]
        for c in clients:
            for act, body in attempts:
                r = c.post(_url(s["id"], act), **({"json": body} if body is not None else {}))
                assert r.status_code == 403, act
        assert session_clock.list_for_session(_con(), s["id"]) == []
        researcher, _ = _as("researcher")
        assert researcher.post(_url(s["id"], "pause"), json={}).status_code == 200

    def test_an_unknown_session_and_an_ordinary_one(self):
        staff, staff_id = _as("admin")
        assert staff.post(_url(99999, "pause"), json={}).status_code == 404
        assert staff.post("/api/dialectics", json={"name": "Mine"}).status_code in (200, 201)
        staff.get("/api/sessions")
        (ordinary,) = pdb.list_sessions_for_actor(_con(), staff_id)
        sid = ordinary["id"]
        for act, body in (
            ("pause", {}),
            ("resume", None),
            ("give-back", {"minutes": 2, "reason": "The wifi dropped."}),
        ):
            r = staff.post(_url(sid, act), **({"json": body} if body is not None else {}))
            assert r.status_code == 404, (act, r.text)


# ─── The module, on its own ──────────────────────────────────────────


class TestTheArithmetic:
    def test_effective_elapsed_never_goes_below_zero(self):
        totals = {"paused_seconds": 50, "time_given_back_seconds": 100}
        assert session_clock.effective_elapsed(400, totals) == 250
        assert session_clock.effective_elapsed(120, totals) == 0
        assert session_clock.effective_elapsed(None, totals) is None

    def test_validate_minutes(self):
        ok = session_clock.validate_minutes
        assert ok(29, task_seconds=3600, already_seconds=0) == 29
        with pytest.raises(session_clock.ClockError, match="at most 29 more minutes"):
            ok(30, task_seconds=3600, already_seconds=0)
        with pytest.raises(session_clock.ClockError, match="at most 1 more minute here"):
            ok(2, task_seconds=3600, already_seconds=28 * 60)
        for bad in (True, 2.5, "3", None):
            with pytest.raises(session_clock.ClockError, match="whole minutes"):
                ok(bad, task_seconds=3600, already_seconds=0)
        assert ok(5, task_seconds=3600, already_seconds=0, on_clock_seconds=300) == 5
        with pytest.raises(session_clock.ClockError, match="Only 1 minute has passed"):
            ok(2, task_seconds=3600, already_seconds=0, on_clock_seconds=119)

    def test_a_note_is_trimmed_and_bounded(self):
        assert session_clock.validate_reason("  a   break \n") == "a break"
        assert session_clock.validate_reason(None) == ""
        with pytest.raises(session_clock.ClockError):
            session_clock.validate_reason("x" * (session_clock.REASON_MAX_CHARS + 1))

    def test_nothing_in_the_package_deletes_a_clock_row(self):
        """…but for the one sanctioned exception: the erasure of a
        participant's data on withdrawal (withdrawal.py), which the
        approved procedure requires and which is logged in its own table."""
        import pathlib
        import re

        import elenchus

        root = pathlib.Path(elenchus.__file__).parent
        for path in root.rglob("*.py"):
            if path.name == "withdrawal.py":
                continue
            text = path.read_text()
            assert not re.search(r"DELETE\s+FROM\s+session_clock_adjustments", text, re.I), path
            assert not re.search(r"DELETE\s+FROM\s+session_log_entries", text, re.I), path


# ─── The export ──────────────────────────────────────────────────────


class TestTheExport:
    def test_the_clock_travels_with_the_session(self, tmp_path):
        admin, admin_id = _as("admin")
        runner, runner_id = _as("researcher", "Runner")
        p, s, _row = _at_task(admin)
        _backdate(s["id"], 9)
        runner.post(_url(s["id"], "pause"), json={"reason": "a break"})
        _backdate_pause(s["id"], 2)
        runner.post(_url(s["id"], "resume"))
        runner.post(
            _url(s["id"], "give-back"), json={"minutes": 3, "reason": "The page froze twice."}
        )
        p.put("/api/study/session/text", json={"content": "x", "trigger": "autosave"})
        assert p.post("/api/study/session/finish", json={"content": "Done."}).status_code == 200

        result = study_export.export_study("CLK", output_dir=str(tmp_path), exported_by=admin_id)
        with tarfile.open(result["archive"]) as tar:
            names = tar.getnames()
            clock_name = next(n for n in names if n.endswith("/clock.json"))
            clock = json.load(io.TextIOWrapper(tar.extractfile(clock_name), "utf-8"))
            manifest_name = next(n for n in names if n.endswith("manifest.json"))
            manifest = json.load(io.TextIOWrapper(tar.extractfile(manifest_name), "utf-8"))
            dev_name = next(n for n in names if n.endswith("/deviations.json") and "sessions" in n)
            deviations = json.load(io.TextIOWrapper(tar.extractfile(dev_name), "utf-8"))
        assert clock["pause_count"] == 1 and _near(clock["paused_seconds"], 120)
        assert clock["time_given_back_seconds"] == 180
        pause, lost = clock["adjustments"]
        assert pause["kind"] == "pause" and pause["reason"] == "a break"
        assert lost["kind"] == "time_lost" and lost["seconds"] == 180
        # Whoever ran the session is a pseudonym, never an id — even though
        # they enrolled nobody.
        assert pause["started_by"].startswith("R-") and pause["ended_by"] == pause["started_by"]
        assert runner_id not in (pause["started_by"], lost["started_by"])
        assert "UNMAPPED" not in json.dumps(clock) + json.dumps(deviations)
        assert deviations[0]["minutes"] == 3
        assert manifest["versions"]["export_format"] == "11"
        assert manifest["versions"]["questionnaires"]["order"] == [
            "nasa_tlx",
            "eeq",
            "tias",
            "sus",
        ]
