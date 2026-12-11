"""The administrator's log of a session (session_log.py, platform
migration 0030).

The session protocol ends with a log sheet, "completed by the
administrator at the end of every session, before leaving the call".
Most of it the application already records; two things it asks of the
person — whether consent was confirmed aloud, and anything the
participant said about foreknowledge, distress or the procedure.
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

from elenchus import auth, questionnaires, session_log, study_export
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

CONFIG = {
    "topic_a_title": "Kinds of tides",
    "topic_b_title": "Kinds of clouds",
    "min_gap_hours": 0,
    "task_minutes": 20,
}
# A remark nobody else would write, so a leak shows.
MARKER = "she had read the Darwin Core term list on the train"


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
            "survey_responses",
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


def _at_task(staff: TestClient, study: str = "LOG") -> tuple[TestClient, dict, dict]:
    assert staff.put(f"/api/admin/study/{study}/config", json=CONFIG).status_code == 200
    r = staff.post(f"/api/admin/study/{study}/participants", json={"display_name": "Ada Lovelace"})
    assert r.status_code == 200, r.text
    row = r.json()
    p = TestClient(app)
    assert p.post(f"/api/study/{row['sessions'][0]['token']}").status_code == 200
    assert p.post("/api/study/session/begin-tutorial").status_code == 200
    r = p.post("/api/study/session/begin-task")
    assert r.status_code == 200, r.text
    return p, r.json(), row


def _url(session_id: int) -> str:
    return f"/api/admin/study/sessions/{session_id}/log"


def _calls(actor_id: int, *models: tuple[str, str]) -> None:
    """Usage rows as the recorder writes them: (requested, reported)."""
    with get_registry().platform_lock:
        for requested, reported in models:
            pdb.record_usage(
                _con(),
                actor_id=actor_id,
                base_id=None,
                model=requested,
                category="success",
                prompt_tokens=10,
                completion_tokens=5,
                cost_usd=0.0,
                attempts=1,
                latency_ms=1,
                purpose="dialectic_turn",
                response_model=reported,
            )


def _answer_battery(p: TestClient, session_id: int, names=questionnaires.ORDER) -> None:
    for name in names:
        items = questionnaires.INSTRUMENTS[name]["items"]
        responses = {i["id"]: i["scale_min"] for i in items}
        r = p.post(
            f"/api/study/session/{session_id}/survey",
            json={"instrument": name, "responses": responses},
        )
        assert r.status_code == 200, r.text


# ─── The sheet ───────────────────────────────────────────────────────


class TestTheSheetIsReadFromTheRecord:
    def test_a_session_on_the_task(self):
        staff, _ = _as("researcher", "Steve")
        _p, s, row = _at_task(staff)
        sheet = staff.get(_url(s["id"])).json()
        assert sheet["participant_code"] == row["participant_code"] == "P01"
        assert sheet["period"] == 1 and sheet["sequence"] in ("A", "B", "C", "D")
        assert sheet["condition"] == row["sessions"][0]["condition"]
        assert sheet["topic_title"] == row["sessions"][0]["topic_title"]
        assert sheet["state"] == "active" and sheet["task_minutes"] == 20
        assert sheet["opened_at"] and sheet["closed_at"] is None
        assert sheet["text"]["submitted"] is False
        assert sheet["questionnaires"] == {
            "order": ["nasa_tlx", "eeq", "tias", "sus"],
            "completed": [],
            "complete": False,
        }
        assert sheet["adjustments"] == [] and sheet["deviations"] == []
        assert sheet["entry"] is None and sheet["earlier_entries"] == []
        assert sheet["form"]["version"] == session_log.FORM_VERSION
        assert "Consent confirmed aloud" in sheet["form"]["questions"]["consent_confirmed"]
        # The person is the code on this sheet, never the name.
        assert "Ada" not in json.dumps(sheet)

    def test_it_fills_in_as_the_session_goes(self):
        staff, _ = _as("researcher", "Steve")
        p, s, _row = _at_task(staff)
        _calls(s["actor_id"], ("claude-opus-4-8", "claude-opus-4-8-20260115"))
        staff.post(f"/api/admin/study/sessions/{s['id']}/clock/pause", json={"reason": "a break"})
        staff.post(f"/api/admin/study/sessions/{s['id']}/clock/resume")
        staff.post(
            f"/api/admin/study/sessions/{s['id']}/deviations",
            json={
                "kind": "personal_information",
                "note": "typed a colleague's name",
                "minutes": None,
            },
        )
        p.put("/api/study/session/text", json={"content": "Tides rise.", "trigger": "autosave"})
        assert (
            p.post("/api/study/session/finish", json={"content": "Tides rise."}).status_code == 200
        )
        p.post("/api/study/session/advance", json={"to_state": "surveyed"})
        _answer_battery(p, s["id"], names=("nasa_tlx", "eeq"))

        sheet = staff.get(_url(s["id"])).json()
        assert sheet["models"]["reported"] == ["claude-opus-4-8-20260115"]
        assert sheet["models"]["configured"]
        (pause,) = sheet["adjustments"]
        assert pause["kind"] == "pause" and pause["reason"] == "a break"
        assert sheet["clock"]["pause_count"] == 1
        (deviation,) = sheet["deviations"]
        assert deviation["kind"] == "personal_information" and deviation["minutes"] is None
        assert (
            sheet["text"]["submitted"] is True and sheet["text"]["submitted_by"] == "participant"
        )
        assert (
            sheet["text"]["on_the_clock_seconds"] is not None and sheet["text"]["word_count"] == 2
        )
        assert sheet["questionnaires"]["completed"] == ["nasa_tlx", "eeq"]
        assert sheet["questionnaires"]["complete"] is False
        _answer_battery(p, s["id"], names=("tias", "sus"))
        assert staff.get(_url(s["id"])).json()["questionnaires"]["complete"] is True

    def test_two_models_in_one_session_both_show(self):
        staff, _ = _as("researcher")
        _p, s, _row = _at_task(staff)
        _calls(
            s["actor_id"],
            ("claude-opus-4-8", "claude-opus-4-8-20260115"),
            ("claude-opus-4-8", "claude-opus-4-8-20260115"),
            ("claude-opus-4-8", "claude-opus-4-8-20260301"),
            ("some-local-model", ""),
        )
        assert staff.get(_url(s["id"])).json()["models"]["reported"] == [
            "claude-opus-4-8-20260115",
            "claude-opus-4-8-20260301",
            "some-local-model",
        ]

    def test_a_hand_issued_link_has_no_code_and_no_sequence(self):
        staff, _ = _as("researcher")
        assert staff.put("/api/admin/study/LOG/config", json=CONFIG).status_code == 200
        r = staff.post(
            "/api/admin/study/tokens",
            json={"study_id": "LOG", "condition": "baseline", "display_name": "Walk-in"},
        )
        p = TestClient(app)
        p.post(f"/api/study/{r.json()['token']}")
        sid = p.get("/api/study/session").json()["id"]
        sheet = staff.get(_url(sid)).json()
        assert sheet["participant_code"] is None and sheet["sequence"] is None
        assert sheet["condition"] == "baseline" and sheet["state"] == "briefing"


# ─── The entry ───────────────────────────────────────────────────────


class TestTheAdministratorsEntry:
    def test_saving_it(self, caplog):
        staff, staff_id = _as("researcher", "Steve Van Tuyl")
        _p, s, _row = _at_task(staff)
        _calls(s["actor_id"], ("claude-opus-4-8", "claude-opus-4-8-20260115"))
        with caplog.at_level(logging.INFO, logger="elenchus.session_log"):
            r = staff.post(
                _url(s["id"]),
                json={"consent_confirmed": True, "remarks": f"  P01 said {MARKER}.\r\n"},
            )
        assert r.status_code == 200, r.text
        entry = r.json()["entry"]
        assert entry["consent_confirmed"] is True and entry["remarks"] == f"P01 said {MARKER}."
        assert entry["logged_by_name"] == "Steve Van Tuyl" and entry["logged_by"] == staff_id
        assert entry["logged_at_utc"].endswith("Z")
        assert entry["form_version"] == session_log.FORM_VERSION
        # The model identifiers as the application showed them at that moment.
        assert entry["models_reported"] == ["claude-opus-4-8-20260115"]
        assert entry["model_configured"] == r.json()["models"]["configured"]
        assert f"Session log saved: session={s['id']}" in caplog.text
        assert "consent_confirmed=True" in caplog.text
        # The journal says a log was saved, not what the participant said.
        assert MARKER not in caplog.text

    def test_consent_must_be_answered(self):
        staff, _ = _as("researcher")
        _p, s, _row = _at_task(staff)
        r = staff.post(_url(s["id"]), json={"remarks": "nothing to report"})
        assert r.status_code == 422 and "yes or no" in r.json()["detail"]["user_message"]
        r = staff.post(
            _url(s["id"]),
            json={"consent_confirmed": True, "remarks": "x" * (session_log.REMARKS_MAX_CHARS + 1)},
        )
        assert r.status_code == 422
        assert session_log.entries(_con(), s["id"]) == []

    def test_a_no_is_recorded_and_shouted_about(self, caplog):
        staff, _ = _as("researcher")
        _p, s, _row = _at_task(staff)
        with caplog.at_level(logging.WARNING, logger="elenchus.session_log"):
            r = staff.post(_url(s["id"]), json={"consent_confirmed": False})
        assert r.status_code == 200 and r.json()["entry"]["consent_confirmed"] is False
        assert "CONSENT NOT CONFIRMED ALOUD" in caplog.text

    def test_a_correction_is_a_new_entry_and_the_newest_counts(self):
        staff, _ = _as("researcher", "Steve")
        other, _ = _as("admin", "Brad")
        _p, s, _row = _at_task(staff)
        staff.post(_url(s["id"]), json={"consent_confirmed": False, "remarks": "slip"})
        r = other.post(_url(s["id"]), json={"consent_confirmed": True, "remarks": "corrected"})
        sheet = r.json()
        assert sheet["entry"]["consent_confirmed"] is True
        assert sheet["entry"]["logged_by_name"] == "Brad"
        (earlier,) = sheet["earlier_entries"]
        assert earlier["consent_confirmed"] is False and earlier["remarks"] == "slip"
        assert earlier["logged_by_name"] == "Steve"
        assert len(session_log.entries(_con(), s["id"])) == 2
        assert session_log.latest(_con(), s["id"])["remarks"] == "corrected"

    def test_the_roster_says_whether_a_session_has_its_log(self):
        staff, _ = _as("researcher", "Steve")
        _p, s, _row = _at_task(staff)

        def roster_session():
            body = staff.get("/api/admin/study/LOG/participants").json()
            return body["participants"][0]["sessions"][0]

        assert roster_session()["log"] is None
        staff.post(_url(s["id"]), json={"consent_confirmed": True, "remarks": f"P01 {MARKER}"})
        log = roster_session()["log"]
        assert log["consent_confirmed"] is True and log["logged_by_name"] == "Steve"
        assert log["logged_at_utc"].endswith("Z")
        # The roster carries that there is a log, not the remarks.
        assert MARKER not in staff.get("/api/admin/study/LOG/participants").text


# ─── Who may read and write it ───────────────────────────────────────


class TestWhoMayReadAndWriteIt:
    def test_staff_only(self):
        staff, _ = _as("admin")
        p, s, _row = _at_task(staff)
        staff.post(_url(s["id"]), json={"consent_confirmed": True, "remarks": MARKER})
        body = {"consent_confirmed": True, "remarks": "x"}
        anon = TestClient(app)
        assert anon.get(_url(s["id"])).status_code == 401
        assert anon.post(_url(s["id"]), json=body).status_code == 401
        for c in (_as("judge")[0], _as("user")[0], p):
            r = c.get(_url(s["id"]))
            assert r.status_code == 403 and MARKER not in r.text
            assert c.post(_url(s["id"]), json=body).status_code == 403
        assert len(session_log.entries(_con(), s["id"])) == 1
        researcher, _ = _as("researcher")
        assert researcher.get(_url(s["id"])).status_code == 200

    def test_the_participant_page_never_carries_it(self):
        staff, _ = _as("admin")
        p, s, _row = _at_task(staff)
        staff.post(_url(s["id"]), json={"consent_confirmed": True, "remarks": MARKER})
        for path in ("/api/study/session", "/api/study/session/clock"):
            assert MARKER not in p.get(path).text

    def test_an_unknown_session(self):
        staff, _ = _as("admin")
        assert staff.get(_url(99999)).status_code == 404
        r = staff.post(_url(99999), json={"consent_confirmed": True})
        assert r.status_code == 404


# ─── The export ──────────────────────────────────────────────────────


class TestTheExport:
    def test_the_log_travels_with_the_session_without_the_name(self, tmp_path):
        admin, admin_id = _as("admin", "Brad")
        runner, runner_id = _as("researcher", "Steve Van Tuyl")
        p, s, _row = _at_task(admin)
        runner.post(_url(s["id"]), json={"consent_confirmed": False, "remarks": "slip"})
        runner.post(_url(s["id"]), json={"consent_confirmed": True, "remarks": f"P01: {MARKER}"})
        p.put("/api/study/session/text", json={"content": "x", "trigger": "autosave"})
        assert p.post("/api/study/session/finish", json={"content": "Done."}).status_code == 200

        result = study_export.export_study("LOG", output_dir=str(tmp_path), exported_by=admin_id)
        with tarfile.open(result["archive"]) as tar:
            names = tar.getnames()
            name = next(n for n in names if n.endswith("/session_log.json"))
            log = json.load(io.TextIOWrapper(tar.extractfile(name), "utf-8"))
            manifest_name = next(n for n in names if n.endswith("manifest.json"))
            manifest = json.load(io.TextIOWrapper(tar.extractfile(manifest_name), "utf-8"))
            everything = "".join(
                tar.extractfile(m).read().decode("utf-8", "replace")
                for m in tar.getmembers()
                if m.isfile() and m.name.endswith(".json")
            )
        assert log["form_version"] == session_log.FORM_VERSION
        assert set(log["questions"]) == {"consent_confirmed", "remarks"}
        first, second = log["entries"]
        assert first["consent_confirmed"] is False and second["consent_confirmed"] is True
        assert second["remarks"] == f"P01: {MARKER}"
        assert second["logged_by"].startswith("R-") and "logged_by_name" not in second
        assert "Steve Van Tuyl" not in everything and "UNMAPPED" not in everything
        assert manifest["versions"]["session_log_form"] == session_log.FORM_VERSION
        with open(result["pseudonym_file"]) as f:
            key = f.read()
        assert MARKER not in key


# ─── The module, on its own ──────────────────────────────────────────


class TestTheForm:
    def test_validate(self):
        assert session_log.validate(True, None) == (True, "")
        assert session_log.validate(False, " a\r\nb ") == (False, "a\nb")
        for bad in (None, "yes", 1, 0):
            with pytest.raises(session_log.LogError, match="yes or no"):
                session_log.validate(bad, "")

    def test_the_form_version_is_pinned_to_its_wording(self):
        """Bump FORM_VERSION when either question changes — it is stamped
        on every entry and in the export."""
        import hashlib

        text = json.dumps(session_log.QUESTIONS, sort_keys=True).encode()
        assert (session_log.FORM_VERSION, hashlib.sha256(text).hexdigest()[:16]) == (
            "1",
            "179aacfbfaa12e91",
        )
