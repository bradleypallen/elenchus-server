"""Three things the data management plan asks of the records themselves,
which cannot be added after the fact:

- "Each session record will carry … the application release tag" —
  `session_releases`, written where a session is created or moved on;
- "An append-only deviations log will record protocol deviations,
  withdrawals and data requests" — `study_log.py` holds what a session's
  deviations and the withdrawals log cannot, and `combined` is the one log;
- the record of claims and tensions is published "with its move log" —
  so the move log is an item of the participant's review, and of the
  open release.
"""

from __future__ import annotations

import io
import json
import logging
import pathlib
import re
import tarfile

import pytest
from fastapi.testclient import TestClient

import elenchus
from elenchus import material_review, study_export
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

from .test_material_review import (  # noqa: F401  (the fixture cleans, and gives a canned model)
    _both_sessions,
    _clean,
    _con,
    _enrol,
    _material,
    _save,
    _session,
    _staff,
    _study,
)


@pytest.fixture(autouse=True)
def _clean_more(_clean):  # noqa: F811  (the imported fixture, asked for by name)
    reg = get_registry()
    with reg.platform_lock:
        for table in ("study_log_entries", "session_releases"):
            reg.platform_con().execute(f"DELETE FROM {table}")
    yield


# ─── The release tag ─────────────────────────────────────────────────


class TestTheReleaseTag:
    def test_every_session_carries_the_release_it_ran_under(self, tmp_path):
        admin = _staff("admin")
        _study(admin)
        row = _enrol(admin)
        _session(row["sessions"][0]["token"])
        session_id = _con().execute("SELECT id FROM sessions").fetchone()[0]
        (only,) = pdb.list_session_releases(_con(), session_id)
        assert only["release"] == elenchus.__version__ and only["first_seen_at_utc"].endswith("Z")
        # One row however many times the session moved on under that release.
        assert _con().execute("SELECT count(*) FROM session_releases").fetchone()[0] == 1
        admin_id = _con().execute("SELECT id FROM actors WHERE kind = 'admin'").fetchone()[0]
        result = study_export.export_study("REV", output_dir=str(tmp_path), exported_by=admin_id)
        with tarfile.open(result["archive"]) as tar:
            member = next(n for n in tar.getnames() if n.endswith("/session.json"))
            session = json.load(io.TextIOWrapper(tar.extractfile(member), "utf-8"))
        assert [r["release"] for r in session["releases"]] == [elenchus.__version__]

    def test_a_session_that_spans_an_upgrade_has_both(self, monkeypatch):
        admin = _staff()
        _study(admin)
        row = _enrol(admin)
        p = TestClient(app)
        assert p.post(f"/api/study/{row['sessions'][0]['token']}").status_code == 200
        monkeypatch.setattr(elenchus, "__version__", "9.9.9")
        assert p.post("/api/study/session/begin-tutorial").status_code == 200
        session_id = _con().execute("SELECT id FROM sessions").fetchone()[0]
        releases = [r["release"] for r in pdb.list_session_releases(_con(), session_id)]
        assert len(releases) == 2 and "9.9.9" in releases

    def test_a_fault_in_it_never_costs_a_session(self, monkeypatch, caplog):
        admin = _staff()
        _study(admin)
        row = _enrol(admin)
        with get_registry().platform_lock:
            _con().execute("ALTER TABLE session_releases RENAME TO session_releases_gone")
        try:
            with caplog.at_level(logging.ERROR, logger="elenchus.db.platform"):
                r = TestClient(app).post(f"/api/study/{row['sessions'][0]['token']}")
            assert r.status_code == 200 and "Could not record the release" in caplog.text
        finally:
            with get_registry().platform_lock:
                _con().execute("ALTER TABLE session_releases_gone RENAME TO session_releases")


# ─── The protocol log ────────────────────────────────────────────────


class TestTheProtocolLog:
    URL = "/api/admin/study/REV/protocol-log"

    def test_a_data_request_and_a_deviation_with_no_session(self, caplog):
        staff = _staff()
        _study(staff, form=False)
        _enrol(staff, agree=None)
        assert staff.get(self.URL).json()["log"] == []
        with caplog.at_level(logging.WARNING, logger="elenchus.study_log"):
            r = staff.post(
                self.URL,
                json={
                    "kind": "data_request",
                    "participant_code": "P01",
                    "happened_on": "2026-12-10",
                    "note": "Asked by email for a copy of everything held about them; sent 12 Dec.",
                },
            )
        assert r.status_code == 200, r.text
        assert "Protocol log entry" in caplog.text and "copy of everything" not in caplog.text
        r = staff.post(
            self.URL, json={"kind": "deviation", "note": "A link was sent to the wrong address."}
        )
        (first, second) = r.json()["log"]
        assert (first["source"], first["kind"], first["participant_code"]) == (
            "study",
            "data_request",
            "P01",
        )
        assert first["note"].startswith("On 2026-12-10: Asked by email")
        assert second["participant_code"] is None and second["by"] == "Researcher"

    def test_it_is_one_log_with_the_sessions_deviations_and_the_withdrawals(self):
        admin = _staff("admin")
        _study(admin, form=False)
        row = _enrol(admin, agree=None)
        p = TestClient(app)
        opened = p.post(f"/api/study/{row['sessions'][0]['token']}").json()
        admin.post(
            f"/api/admin/study/sessions/{opened['session_id']}/deviations",
            json={"kind": "other", "note": "The call dropped for a minute."},
        )
        admin.post(
            self.URL, json={"kind": "other", "note": "The study lead changed the gap to 48 hours."}
        )
        admin.post(
            f"/api/admin/study/REV/participants/{row['id']}/withdraw", json={"data": "kept"}
        )
        log = admin.get(self.URL).json()["log"]
        assert [line["source"] for line in log] == ["session", "study", "session", "withdrawal"]
        assert log[0]["participant_code"] == "P01" and log[0]["period"] == 1
        assert log[2]["kind"] == "interruption" and log[3]["kind"] == "withdrawal, data kept"
        assert "Real Name" not in json.dumps(log)

    def test_what_an_entry_must_be(self):
        staff = _staff()
        _study(staff, form=False)
        for body in (
            {"kind": "gossip", "note": "Something that happened."},
            {"kind": "deviation", "note": "short"},
            {"kind": "deviation", "note": "x" * 1001},
            {"kind": "deviation", "note": "A real sentence.", "participant_code": "P77"},
            {"kind": "deviation", "note": "A real sentence.", "happened_on": "2999-01-01"},
            {"kind": "deviation", "note": "A real sentence.", "happened_on": "yesterday"},
        ):
            r = staff.post(self.URL, json=body)
            assert r.status_code == 422 and r.json()["detail"]["user_message"], body
        assert _con().execute("SELECT count(*) FROM study_log_entries").fetchone()[0] == 0
        for kind in ("user", "judge"):
            other = _staff(kind)
            assert other.get(self.URL).status_code == 403 and other.post(
                self.URL, json={}
            ).status_code in (403, 422)
        assert TestClient(app).get(self.URL).status_code == 401
        assert staff.get("/api/admin/study/NOPE/protocol-log").status_code == 404

    def test_it_is_in_the_export_and_never_changed(self, tmp_path):
        admin = _staff("admin")
        _study(admin, form=False)
        admin.post(self.URL, json={"kind": "data_request", "note": "A request to see their data."})
        admin_id = _con().execute("SELECT id FROM actors WHERE kind = 'admin'").fetchone()[0]
        result = study_export.export_study("REV", output_dir=str(tmp_path), exported_by=admin_id)
        with tarfile.open(result["archive"]) as tar:
            names = tar.getnames()
            (entry,) = json.load(
                io.TextIOWrapper(
                    tar.extractfile(next(n for n in names if n.endswith("/protocol_log.json"))),
                    "utf-8",
                )
            )
            manifest = json.load(
                io.TextIOWrapper(
                    tar.extractfile(next(n for n in names if n.endswith("manifest.json"))), "utf-8"
                )
            )
        assert entry["kind"] == "data_request" and entry["logged_by"].startswith("R-")
        assert "logged_by_name" not in entry and manifest["versions"]["export_format"] == "11"
        root = pathlib.Path(elenchus.__file__).parent
        for path in root.rglob("*.py"):
            text = path.read_text()
            assert not re.search(
                r"(DELETE\s+FROM|UPDATE)\s+(study_log_entries|session_releases)", text, re.I
            ), path


# ─── The move log ────────────────────────────────────────────────────


class TestTheMoveLog:
    EVENTS = [
        {"event_type": "COMMIT", "outcome": "applied", "source": "opponent", "payload": {"proposition": "Tides are periodic."}},
        {"event_type": "COMMIT", "outcome": "noop", "source": "opponent", "payload": {"proposition": "Ignored."}},
        {"event_type": "PROPOSE_TENSION", "outcome": "applied", "source": "opponent",
         "payload": {"tension_id": 3, "gamma": ["Tides are periodic."], "delta": ["Tides are random."], "reason": "why"}},
        {"event_type": "ACCEPT_TENSION", "outcome": "applied", "source": "ui", "payload": {"tension_id": 3}},
        {"event_type": "RETRACT", "outcome": "applied", "source": "text", "payload": {"proposition": "Tides are periodic."}},
        {"event_type": "CONTEST_TENSION", "outcome": "dropped", "source": "opponent", "payload": {"tension_id": 9}},
    ]  # fmt: skip

    def test_one_passage_per_move_that_changed_the_record(self):
        units = material_review.move_units(self.EVENTS)
        assert [u["text"] for u in units] == [
            "1. Committed to: Tides are periodic. — from the exchange",
            "2. A tension was raised no. 3: Tides are periodic.  ⟶  Tides are random.  (why) — from the exchange",
            "3. Accepted the tension no. 3 — by your own click",
            "4. Took back: Tides are periodic. — from a change to your draft",
        ]
        assert [u["ref"] for u in units] == [
            "Tides are periodic.", "tension:3", "tension:3", "Tides are periodic.",
        ]  # fmt: skip
        # The record's passages carry the same references, so the page can pair them.
        record = material_review.record_units(
            {
                "commitments": ["Tides are periodic."],
                "open": [{"id": 3, "gamma": ["a"], "delta": ["b"]}],
            }
        )
        assert [u["ref"] for u in record] == ["Tides are periodic.", "tension:3"]

    def test_it_is_theirs_to_review_and_goes_into_the_release_as_they_left_it(self):
        admin = _staff("admin")
        _study(admin)
        row = _enrol(admin)
        _both_sessions(row)
        view = _material(row)
        kinds = {i["key"]: i for i in view["items"]}
        moves_key = next((k for k in kinds if k.endswith(".moves")), None)
        record_key = next((k for k in kinds if k.endswith(".record")), None)
        if moves_key is None:
            pytest.skip("the canned model made no move in the structured session")
        assert record_key is None or record_key.split(".")[0] == moves_key.split(".")[0]
        assert all("ref" in u for u in kinds[moves_key]["units"])
        assert _save(row, removed={moves_key: [0]}, finished=True).status_code == 200
        built = admin.post("/api/admin/study/REV/release").json()
        got = admin.get(f"/api/admin/study/REV/releases/{built['name']}")
        with tarfile.open(fileobj=io.BytesIO(got.content)) as tar:
            members = {m.name.split("/", 1)[1]: m for m in tar.getmembers() if m.isfile()}
            period = moves_key[1]
            moves = json.load(
                io.TextIOWrapper(
                    tar.extractfile(members[f"material/P01/session-{period}/moves.json"]), "utf-8"
                )
            )
            manifest = json.load(
                io.TextIOWrapper(tar.extractfile(members["manifest.json"]), "utf-8")
            )
        assert moves[0] == {"move": 1, "text": material_review.REMOVED_MARK}
        assert len(moves) == len(kinds[moves_key]["units"])
        assert manifest["deposit_ready"] is False and "De-identify" in manifest["before_deposit"]
        assert manifest["versions"]["release_format"] == "3"
