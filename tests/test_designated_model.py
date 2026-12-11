"""A study's designated model (designated_model.py, platform migration 0031).

The study's rules name one fixed identifier for all dialogue inference —
"no floating alias and no preview model" — and the session protocol has
the administrator "check in the application that the designated model
identifier is active" and act when "the application reports a different
model identifier". These tests stage each of those with a stand-in for
the provider.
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

from elenchus import alerting, auth, designated_model, study_export
from elenchus import server as srv
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

from .model_fakes import FakeLLM

CONFIG = {"topic_a_title": "A", "topic_b_title": "B", "min_gap_hours": 0, "task_minutes": 20}
MODEL = "claude-test-1"
DRAFT = "Tides rise and fall. The Moon drives them. The Sun helps a little."


class _Capture:
    def __init__(self):
        self.alerts: list[alerting.Alert] = []

    def send(self, alert: alerting.Alert) -> None:
        self.alerts.append(alert)


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "probe_results",
            "probe_runs",
            "probe_sets",
            "model_checks",
            "study_model_designations",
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
    alerting.set_dispatcher_for_tests(None)


@pytest.fixture
def sent() -> list[alerting.Alert]:
    capture = _Capture()
    alerting.set_dispatcher_for_tests(alerting.Dispatcher([capture], dedup_window_minutes=5))
    return capture.alerts


@pytest.fixture
def llm(monkeypatch) -> FakeLLM:
    """The application set to MODEL, answered by a stand-in that says so."""
    fake = FakeLLM(MODEL)
    monkeypatch.setattr(srv.opponent, "_llm_client", fake)
    monkeypatch.setattr(srv.opponent, "model", MODEL)
    return fake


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


def _study(staff: TestClient, study: str = "MOD") -> None:
    assert staff.put(f"/api/admin/study/{study}/config", json=CONFIG).status_code == 200


def _designate(staff: TestClient, model: str = MODEL, reason: str = "", study: str = "MOD"):
    return staff.put(f"/api/admin/study/{study}/model", json={"model": model, "reason": reason})


def _participant(staff: TestClient, study: str = "MOD") -> tuple[TestClient, dict]:
    r = staff.post(f"/api/admin/study/{study}/participants", json={"display_name": "Ada Lovelace"})
    assert r.status_code == 200, r.text
    row = r.json()
    p = TestClient(app)
    assert p.post(f"/api/study/{row['sessions'][0]['token']}").status_code == 200
    return p, row


def _to_first_turn(p: TestClient) -> dict:
    """The tutorial's opening turn — the first call a session makes."""
    assert p.post("/api/study/session/begin-tutorial").status_code == 200
    p.put("/api/study/session/text", json={"content": DRAFT, "trigger": "autosave"})
    r = p.post("/api/study/session/positum")
    assert r.status_code == 200, r.text
    return r.json()["session"]


# ─── Designating ─────────────────────────────────────────────────────


class TestDesignating:
    def test_a_study_starts_with_none(self, llm):
        staff, _ = _as("researcher")
        _study(staff)
        body = staff.get("/api/admin/study/MOD/model").json()
        assert body["state"] == "none" and body["designated"] is None and body["active"] is False
        assert body["configured"] == MODEL and body["history"] == []

    def test_the_first_needs_no_reason_and_a_change_does(self, llm, caplog):
        staff, staff_id = _as("researcher", "Brad")
        _study(staff)
        r = _designate(staff)
        assert r.status_code == 200, r.text
        assert r.json()["designated"] == MODEL
        r = _designate(staff, "claude-test-2")
        assert r.status_code == 422 and "protocol event" in r.json()["detail"]["user_message"]
        with caplog.at_level(logging.WARNING, logger="elenchus.designated_model"):
            r = _designate(staff, "claude-test-2", "The provider retired claude-test-1 in March.")
        assert r.status_code == 200
        assert "DESIGNATED MODEL CHANGED" in caplog.text
        first, second = r.json()["history"]
        assert (first["model"], first["reason"]) == (MODEL, "")
        assert second["model"] == "claude-test-2" and "retired" in second["reason"]
        assert second["set_by"] == "Brad" and second["set_at_utc"].endswith("Z")
        assert designated_model.current(_con(), "MOD")["set_by"] == staff_id

    def test_the_same_identifier_again_is_refused(self, llm):
        staff, _ = _as("researcher")
        _study(staff)
        _designate(staff)
        r = _designate(staff, MODEL, "No reason at all, really.")
        assert r.status_code == 409 and r.json()["detail"]["status"] == "unchanged"
        assert len(designated_model.history(_con(), "MOD")) == 1

    def test_an_identifier_is_one_word(self, llm):
        staff, _ = _as("researcher")
        _study(staff)
        for bad in ("", "   ", "claude opus", "x" * 201):
            assert _designate(staff, bad).status_code == 422, bad
        assert _designate(staff, "  claude-test-1 ").json()["designated"] == MODEL

    def test_an_unknown_study(self, llm):
        staff, _ = _as("researcher")
        assert staff.get("/api/admin/study/NOPE/model").status_code == 404
        assert _designate(staff, study="NOPE").status_code == 404
        assert staff.post("/api/admin/study/NOPE/model/check").status_code == 404

    def test_staff_only(self, llm):
        staff, _ = _as("admin")
        _study(staff)
        p, _row = _participant(staff)
        attempts = [
            ("get", "/api/admin/study/MOD/model", None),
            ("put", "/api/admin/study/MOD/model", {"model": MODEL}),
            ("post", "/api/admin/study/MOD/model/check", None),
        ]
        anon = TestClient(app)
        for method, url, body in attempts:
            assert (
                getattr(anon, method)(url, **({"json": body} if body else {})).status_code == 401
            )
        for c in (_as("judge")[0], _as("user")[0], p):
            for method, url, body in attempts:
                r = getattr(c, method)(url, **({"json": body} if body else {}))
                assert r.status_code == 403, (method, url)
        assert designated_model.current(_con(), "MOD") is None
        assert llm.requests == []


# ─── Is it active? ───────────────────────────────────────────────────


class TestIsItActive:
    def test_set_checked_and_reported_is_active(self, llm):
        staff, staff_id = _as("researcher")
        _study(staff)
        body = _designate(staff).json()
        assert body["state"] == "unverified" and "Check now" in body["message"]
        r = staff.post("/api/admin/study/MOD/model/check")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["state"] == "active" and body["active"] is True
        assert body["check"] == {
            "outcome": "match",
            "requested": MODEL,
            "reported": MODEL,
            "error": "",
        }
        assert body["verified"]["source"] == "check" and body["verified"]["reported"] == [MODEL]
        # The check is a call like any other: it is in the usage record.
        row = _con().execute("SELECT purpose, actor_id, response_model FROM usage").fetchone()
        assert row == ("model_check", staff_id, MODEL)

    def test_the_application_set_to_another_model(self, llm, monkeypatch):
        staff, _ = _as("researcher")
        _study(staff)
        _designate(staff)
        staff.post("/api/admin/study/MOD/model/check")
        monkeypatch.setattr(srv.opponent, "model", "claude-other-9")
        body = staff.get("/api/admin/study/MOD/model").json()
        assert body["state"] == "not_set" and body["active"] is False
        assert "`claude-other-9`" in body["message"] and "Settings" in body["message"]

    def test_a_floating_alias_is_not_active(self, llm):
        """Asked for a name, the provider answers under a dated identifier:
        the version can move, so this is not a pinned model."""
        llm.reported = "claude-test-1-20270101"
        staff, _ = _as("researcher")
        _study(staff)
        _designate(staff)
        body = staff.post("/api/admin/study/MOD/model/check").json()
        assert body["state"] == "differs" and body["active"] is False
        assert body["check"]["outcome"] == "differs"
        assert "`claude-test-1-20270101`" in body["message"]
        assert "floating alias" in body["message"]

    def test_a_check_made_under_another_setting_does_not_count(self, llm, monkeypatch):
        staff, _ = _as("researcher")
        _study(staff)
        _designate(staff)
        monkeypatch.setattr(srv.opponent, "model", "claude-other-9")
        staff.post("/api/admin/study/MOD/model/check")  # asked for the wrong one
        monkeypatch.setattr(srv.opponent, "model", MODEL)
        assert staff.get("/api/admin/study/MOD/model").json()["state"] == "unverified"

    def test_a_check_from_before_a_new_designation_does_not_count(self, llm, monkeypatch):
        staff, _ = _as("researcher")
        _study(staff)
        _designate(staff, "claude-test-0")
        _designate(staff, MODEL, "Corrected before enrolment opened.")
        assert staff.get("/api/admin/study/MOD/model").json()["state"] == "unverified"
        assert staff.post("/api/admin/study/MOD/model/check").json()["state"] == "active"

    def test_a_failed_check_is_recorded_and_changes_nothing(self, llm):
        staff, _ = _as("researcher")
        _study(staff)
        _designate(staff)
        llm.fail_on = ("Reply with",)
        body = staff.post("/api/admin/study/MOD/model/check").json()
        assert body["check"]["outcome"] == "failed" and "bad day" in body["check"]["error"]
        assert body["state"] == "unverified"
        (check,) = designated_model.checks(_con(), "MOD")
        assert check["outcome"] == "failed" and check["model_reported"] == ""

    def test_the_platform_asks_for_itself_when_a_participant_is_enrolled(self, llm, caplog):
        """Nobody has to remember Check now: enrolling (or scheduling)
        someone in a study whose designated model has not been verified
        makes the check."""
        staff, staff_id = _as("researcher")
        _study(staff)
        _designate(staff)
        assert staff.get("/api/admin/study/MOD/model").json()["state"] == "unverified"
        with caplog.at_level(logging.INFO, logger="elenchus.server"):
            _participant(staff)
        body = staff.get("/api/admin/study/MOD/model").json()
        assert body["state"] == "active" and body["verified"]["source"] == "check"
        assert "Model check started by the platform for MOD" in caplog.text
        (check,) = designated_model.checks(_con(), "MOD")
        assert check["outcome"] == "match" and check["checked_by"] == staff_id
        # Already verified: the next enrolment asks nothing.
        calls = len(llm.requests)
        _participant(staff)
        assert len(llm.requests) == calls

    def test_nothing_to_check_without_a_designation(self, llm):
        staff, _ = _as("researcher")
        _study(staff)
        r = staff.post("/api/admin/study/MOD/model/check")
        assert r.status_code == 409 and r.json()["detail"]["status"] == "not_designated"
        assert llm.requests == []


# ─── A session answered by another model ─────────────────────────────


class TestASessionAnsweredByAnotherModel:
    def test_it_is_logged_on_the_session_and_alerted_once(self, llm, sent, caplog):
        staff, _ = _as("researcher")
        _study(staff)
        _designate(staff)
        p, _row = _participant(staff)
        llm.reported = "claude-test-1-20270101"
        with caplog.at_level(logging.WARNING, logger="elenchus.designated_model"):
            session = _to_first_turn(p)
        (deviation,) = pdb.list_session_deviations(_con(), session_id=session["id"])
        assert deviation["kind"] == "model_mismatch" and deviation["logged_by"] is None
        assert (
            "`claude-test-1-20270101`" in deviation["note"] and f"`{MODEL}`" in deviation["note"]
        )
        assert "MODEL MISMATCH in a study session" in caplog.text
        (alert,) = [a for a in sent if a.category.startswith("study.model_mismatch")]
        assert alert.category == f"study.model_mismatch.session_{session['id']}"
        assert alert.severity == alerting.Severity.HIGH
        assert "before the task starts" in alert.body
        # A second call under the same identifier adds nothing ...
        r = p.post(f"/api/dialectics/practice-{session['id']}/message", json={"message": "More."})
        assert r.status_code == 200, r.text
        assert len(pdb.list_session_deviations(_con(), session_id=session["id"])) == 1
        # ... a third identifier does.
        llm.reported = "claude-test-1-20270301"
        p.post(f"/api/dialectics/practice-{session['id']}/message", json={"message": "And more."})
        notes = [d["note"] for d in pdb.list_session_deviations(_con(), session_id=session["id"])]
        assert len(notes) == 2 and "20270301" in notes[1]

    def test_two_sessions_are_two_alerts(self, llm, sent):
        """The dispatcher coalesces alerts of one category within its
        window; a second session going wrong must not be swallowed."""
        staff, _ = _as("researcher")
        _study(staff)
        _designate(staff)
        llm.reported = "claude-swapped-2"
        ids = []
        for _n in range(2):
            p, _row = _participant(staff)
            ids.append(_to_first_turn(p)["id"])
        categories = sorted(
            a.category for a in sent if a.category.startswith("study.model_mismatch")
        )
        assert categories == sorted(f"study.model_mismatch.session_{i}" for i in ids)

    def test_the_roster_and_the_log_sheet_show_it(self, llm):
        staff, _ = _as("researcher")
        _study(staff)
        _designate(staff)
        p, _row = _participant(staff)
        session = _to_first_turn(p)

        def roster_model():
            body = staff.get("/api/admin/study/MOD/participants").json()
            return body["participants"][0]["sessions"][0]["model"]

        assert roster_model() == {"designated": MODEL, "reported": [MODEL], "differs": []}
        llm.reported = "claude-swapped-2"
        p.post(f"/api/dialectics/practice-{session['id']}/message", json={"message": "More."})
        assert roster_model() == {
            "designated": MODEL,
            "reported": [MODEL, "claude-swapped-2"],
            "differs": ["claude-swapped-2"],
        }
        sheet = staff.get(f"/api/admin/study/sessions/{session['id']}/log").json()
        assert sheet["models"] == {
            "designated": MODEL,
            "configured": MODEL,
            "reported": [MODEL, "claude-swapped-2"],
        }
        assert [d["kind"] for d in sheet["deviations"]] == ["model_mismatch"]

    def test_a_session_on_the_designated_model_logs_nothing(self, llm, sent):
        staff, _ = _as("researcher")
        _study(staff)
        _designate(staff)
        p, _row = _participant(staff)
        session = _to_first_turn(p)
        assert pdb.list_session_deviations(_con(), session_id=session["id"]) == []
        assert [a for a in sent if a.category.startswith("study.model")] == []

    def test_a_study_without_a_designation_is_left_alone(self, llm, sent):
        staff, _ = _as("researcher")
        _study(staff)
        p, _row = _participant(staff)
        llm.reported = "anything-at-all"
        session = _to_first_turn(p)
        assert pdb.list_session_deviations(_con(), session_id=session["id"]) == []
        assert sent == []
        body = staff.get("/api/admin/study/MOD/participants").json()
        assert body["participants"][0]["sessions"][0]["model"] is None

    def test_someone_who_is_not_a_participant_is_left_alone(self, llm, sent):
        staff, staff_id = _as("researcher")
        _study(staff)
        _designate(staff)
        llm.reported = "claude-swapped-2"
        with get_registry().platform_lock:
            assert (
                designated_model.watch(
                    _con(), actor_id=staff_id, requested=MODEL, reported="claude-swapped-2"
                )
                is None
            )
            assert (
                designated_model.watch(_con(), actor_id=None, requested=MODEL, reported="") is None
            )
        assert sent == []

    def test_a_fault_in_the_watch_never_costs_a_turn(self, llm, monkeypatch):
        staff, _ = _as("researcher")
        _study(staff)
        _designate(staff)
        p, _row = _participant(staff)

        def boom(*a, **k):
            raise RuntimeError("the watch is broken")

        monkeypatch.setattr(designated_model, "study_session_of_actor", boom)
        session = _to_first_turn(p)
        assert session["positum_done"] is True


class TestASessionOpenedOnTheWrongSetting:
    def test_it_is_alerted_before_anything_is_sent(self, llm, sent, monkeypatch, caplog):
        staff, _ = _as("researcher")
        _study(staff)
        _designate(staff)
        monkeypatch.setattr(srv.opponent, "model", "claude-other-9")
        with caplog.at_level(logging.WARNING, logger="elenchus.designated_model"):
            _participant(staff)
        (alert,) = [a for a in sent if a.category == "study.model_not_designated"]
        assert "claude-other-9" in alert.subject and MODEL in alert.subject
        assert "was opened while the application is set to claude-other-9" in caplog.text
        assert llm.requests == []

    def test_nothing_when_the_setting_is_right_or_there_is_no_designation(self, llm, sent):
        staff, _ = _as("researcher")
        _study(staff)
        _participant(staff)
        _study(staff, "OTHER")
        _designate(staff, study="OTHER")
        _participant(staff, "OTHER")
        assert sent == []


# ─── The export ──────────────────────────────────────────────────────


class TestTheExport:
    def test_the_model_record_travels_with_the_study(self, llm, tmp_path):
        admin, admin_id = _as("admin")
        keeper, keeper_id = _as("researcher", "Model Keeper")
        _study(admin)
        _designate(keeper, "claude-test-0")
        _designate(keeper, MODEL, "Corrected before enrolment opened.")
        keeper.post("/api/admin/study/MOD/model/check")
        result = study_export.export_study("MOD", output_dir=str(tmp_path), exported_by=admin_id)
        with tarfile.open(result["archive"]) as tar:
            names = tar.getnames()
            model = json.load(
                io.TextIOWrapper(
                    tar.extractfile(next(n for n in names if n.endswith("/model.json"))), "utf-8"
                )
            )
            manifest = json.load(
                io.TextIOWrapper(
                    tar.extractfile(next(n for n in names if n.endswith("manifest.json"))), "utf-8"
                )
            )
        assert model["designated"] == MODEL
        assert [d["model"] for d in model["designations"]] == ["claude-test-0", MODEL]
        assert "Corrected" in model["designations"][1]["reason"]
        (check,) = model["checks"]
        assert check["outcome"] == "match" and check["model_reported"] == MODEL
        # Whoever looked after the model is a pseudonym, never an id or a name.
        assert (
            check["checked_by"].startswith("R-")
            and model["designations"][0]["set_by"] == check["checked_by"]
        )
        blob = json.dumps(model)
        assert (
            "UNMAPPED" not in blob
            and "Model Keeper" not in blob
            and str(keeper_id) != check["checked_by"]
        )
        assert manifest["versions"]["export_format"] == "11"


# ─── The module, on its own ──────────────────────────────────────────


class TestTheRecord:
    def test_nothing_in_the_package_changes_or_deletes_a_designation(self):
        import pathlib
        import re

        import elenchus

        root = pathlib.Path(elenchus.__file__).parent
        for path in root.rglob("*.py"):
            text = path.read_text()
            for table in (
                "study_model_designations",
                "model_checks",
                "probe_sets",
                "probe_results",
            ):
                assert not re.search(rf"DELETE\s+FROM\s+{table}", text, re.I), (path, table)
                assert not re.search(rf"UPDATE\s+{table}\b", text, re.I), (path, table)
            assert not re.search(r"DELETE\s+FROM\s+probe_runs", text, re.I), path
