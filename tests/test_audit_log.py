"""Tests for the audit log (audit_log.py, platform migration 0028).

The study's data management plan promises that sign-ins, exports, views
of the identifier key and uploads are logged with user and time. These
tests hold the application to it: each of those acts leaves a row, an
act that takes data out is not done when its row cannot be written, and
nothing in the package can change a row afterwards.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from elenchus import audit_log, auth, notice, research_export, study_export
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app
from tests.test_provider_report import _report

SRC = Path(__file__).resolve().parent.parent / "src" / "elenchus"

CONFIG = {
    "topic_a_title": "Occurrence and its relatives in Darwin Core",
    "topic_a_brief": "Occurrence, Organism, Event, MaterialSample.",
    "topic_b_title": "Taxon concepts and names",
    "topic_b_brief": "Name, taxon concept, usage, circumscription.",
    "min_gap_hours": 0,
}


def _con():
    return get_registry().platform_con()


def _data_dir() -> str:
    return os.path.dirname(get_registry().platform_path)


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "audit_log",
            "alerts",
            "consent_events",
            "content_access_log",
            "provider_usage_daily",
            "provider_report_imports",
            "study_texts",
            "participant_session_tokens",
            "study_participants",
            "study_configs",
            "magic_links",
            "invites",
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
    for directory in (
        os.path.join(_data_dir(), "exports"),
        research_export.exports_dir(_data_dir()),
    ):
        if os.path.isdir(directory):
            for name in os.listdir(directory):
                path = os.path.join(directory, name)
                if os.path.isfile(path):
                    os.remove(path)
    yield


def _actor(kind: str, name: str | None = None) -> int:
    actor_id = pdb.create_actor(
        _con(),
        kind=kind,
        email=f"{kind}-{os.urandom(3).hex()}@example.com",
        display_name=name or kind.title(),
        password_hash=auth.hash_password("pw"),
    )
    with get_registry().platform_lock:
        pdb.record_terms_acceptance(_con(), actor_id, notice.NOTICE_VERSION)
    return actor_id


def _as(kind: str, name: str | None = None) -> tuple[TestClient, int]:
    """A signed-in client. The session is made directly, as the other
    test modules do, so it is itself a `login` row with method `direct`."""
    actor_id = _actor(kind, name)
    c = TestClient(app)
    c.cookies.set(auth.SESSION_COOKIE, auth.create_session(actor_id))
    return c, actor_id


def _rows(action: str | None = None) -> list[dict]:
    """Oldest first, optionally one action."""
    rows = list(reversed(audit_log.list_entries(_con(), limit=5000)))
    return [r for r in rows if action is None or r["action"] == action]


def _study(client: TestClient, study: str = "PILOT", names=("Ada Lovelace",)) -> list[dict]:
    r = client.put(f"/api/admin/study/{study}/config", json=CONFIG)
    assert r.status_code == 200, r.text
    enrolled = []
    for name in names:
        r = client.post(f"/api/admin/study/{study}/participants", json={"display_name": name})
        assert r.status_code == 200, r.text
        enrolled.append(r.json())
    return enrolled


def _export(client: TestClient, study: str = "PILOT") -> str:
    """Enrol one person, open their first session, build the export."""
    (person,) = _study(client, study)
    assert TestClient(app).post(f"/api/study/{person['sessions'][0]['token']}").status_code == 200
    r = client.post(f"/api/admin/study/{study}/export")
    assert r.status_code == 200, r.text
    return os.path.basename(r.json()["archive"])


# ─── The module ──────────────────────────────────────────────────────


class TestRecord:
    def test_a_row_says_who_what_and_when(self):
        actor_id = _actor("admin", "Steve")
        before = audit_log.now_utc()
        entry = audit_log.record(
            _con(),
            action=audit_log.UPLOAD,
            actor_id=actor_id,
            subject="consent-P03.pdf",
            study_id="PILOT",
            detail={"size_bytes": 20480},
        )
        assert entry["actor_id"] == actor_id and entry["actor_name"] == "Steve"
        assert entry["actor_kind"] == "admin"
        assert entry["action"] == "upload" and entry["action_label"] == "uploaded a file"
        assert entry["subject"] == "consent-P03.pdf" and entry["study_id"] == "PILOT"
        assert entry["detail"] == {"size_bytes": 20480}
        assert entry["at_utc"].endswith("Z")
        at = _con().execute("SELECT at_utc FROM audit_log WHERE id = ?", [entry["id"]]).fetchone()
        assert before <= at[0] <= audit_log.now_utc()  # naive UTC, not local time

    def test_the_name_is_the_name_at_the_time(self):
        """An account renamed or closed later does not rewrite the log."""
        actor_id = _actor("researcher", "Before")
        audit_log.record(_con(), action=audit_log.UPLOAD, actor_id=actor_id, subject="x")
        with get_registry().platform_lock:
            _con().execute("UPDATE actors SET display_name = 'After' WHERE id = ?", [actor_id])
        (row,) = _rows("upload")
        assert row["actor_name"] == "Before"

    def test_an_act_on_the_server_itself_has_no_account(self):
        entry = audit_log.record(_con(), action=audit_log.EXPORT_MADE, subject="study-X.tar.gz")
        assert entry["actor_id"] is None and entry["actor_name"] == audit_log.SERVER_ITSELF

    def test_an_unknown_action_is_refused(self):
        with pytest.raises(ValueError, match="Unknown audit action"):
            audit_log.record(_con(), action="peeked", subject="x")
        assert _rows() == []

    def test_every_action_belongs_to_exactly_one_of_the_four_kinds(self):
        grouped = [a for _label, actions in audit_log.GROUPS.values() for a in actions]
        assert sorted(grouped) == sorted(audit_log.ACTIONS)
        assert set(audit_log.GROUPS) == {"logins", "exports", "key_views", "uploads"}

    def test_it_is_logged_for_the_journal_too(self, caplog):
        actor_id = _actor("admin")
        with caplog.at_level("INFO", logger="elenchus.audit_log"):
            audit_log.record(_con(), action=audit_log.UPLOAD, actor_id=actor_id, subject="f.json")
        (line,) = [r.getMessage() for r in caplog.records if r.name == "elenchus.audit_log"]
        assert "action=upload" in line and "f.json" in line and f"actor={actor_id}" in line


class TestRecordOnce:
    def _view(self, actor_id, study="PILOT", at=None):
        with get_registry().platform_lock:
            return audit_log.record_once(
                _con(),
                action=audit_log.REGISTER_VIEWED,
                actor_id=actor_id,
                subject=audit_log.REGISTER_SUBJECT,
                study_id=study,
                detail={"participants": 3},
                at=at,
            )

    def test_once_per_person_study_and_window(self):
        a, b = _actor("researcher", "A"), _actor("admin", "B")
        t0 = audit_log.now_utc() - timedelta(hours=5)
        assert self._view(a, at=t0) is not None
        assert self._view(a, at=t0 + timedelta(minutes=59)) is None
        assert self._view(b, at=t0 + timedelta(minutes=1)) is not None  # someone else
        assert self._view(a, study="OTHER", at=t0 + timedelta(minutes=2)) is not None
        assert self._view(a, at=t0 + timedelta(minutes=61)) is not None  # the next hour
        assert len(_rows("register_viewed")) == 4

    def test_the_window_is_an_hour(self):
        assert audit_log.VIEW_WINDOW_MINUTES == 60


class TestReading:
    def _fill(self):
        actor_id = _actor("admin")
        for action in (
            audit_log.LOGIN,
            audit_log.EXPORT_MADE,
            audit_log.EXPORT_DOWNLOADED,
            audit_log.KEY_DOWNLOADED,
            audit_log.REGISTER_VIEWED,
            audit_log.UPLOAD,
        ):
            audit_log.record(_con(), action=action, actor_id=actor_id, subject=action)
        return actor_id

    def test_newest_first_and_by_kind(self):
        self._fill()
        all_ = audit_log.list_entries(_con())
        assert [e["id"] for e in all_] == sorted((e["id"] for e in all_), reverse=True)
        assert {e["action"] for e in audit_log.list_entries(_con(), group="exports")} == {
            "export_made",
            "export_downloaded",
        }
        assert {e["action"] for e in audit_log.list_entries(_con(), group="key_views")} == {
            "key_downloaded",
            "register_viewed",
        }
        with pytest.raises(ValueError):
            audit_log.list_entries(_con(), group="everything")

    def test_paging_back(self):
        self._fill()
        first = audit_log.list_entries(_con(), limit=4)
        rest = audit_log.list_entries(_con(), limit=4, before_id=first[-1]["id"])
        assert len(first) == 4 and len(rest) == 2
        assert not {e["id"] for e in first} & {e["id"] for e in rest}

    def test_summary_counts_each_kind(self):
        self._fill()
        s = audit_log.summary(_con())
        assert s["total"] == 6 and s["since_utc"].endswith("Z")
        assert {g["key"]: g["count"] for g in s["groups"]} == {
            "logins": 1,
            "exports": 2,
            "key_views": 2,
            "uploads": 1,
        }

    def test_an_empty_log(self):
        assert audit_log.summary(_con())["total"] == 0
        assert audit_log.summary(_con())["since_utc"] is None
        assert audit_log.list_entries(_con()) == []


# ─── Sign-ins ────────────────────────────────────────────────────────


class TestSignIns:
    def test_a_password_sign_in(self):
        actor_id = _actor("researcher", "Rosa")
        email = pdb.find_actor_by_id(_con(), actor_id)["email"]
        r = TestClient(app).post("/api/auth/login", json={"email": email, "password": "pw"})
        assert r.status_code == 200
        (row,) = _rows("login")
        assert row["actor_id"] == actor_id and row["actor_name"] == "Rosa"
        assert row["detail"] == {"method": "password"}
        assert row["summary"] == "with a password"

    def test_a_wrong_password_is_not_a_sign_in(self):
        actor_id = _actor("researcher")
        email = pdb.find_actor_by_id(_con(), actor_id)["email"]
        r = TestClient(app).post("/api/auth/login", json={"email": email, "password": "nope"})
        assert r.status_code == 401
        assert _rows("login") == []

    def test_an_emailed_login_link(self):
        actor_id = _actor("judge")
        token = auth.issue_magic_link(pdb.find_actor_by_id(_con(), actor_id)["email"])
        assert TestClient(app).get(f"/api/auth/magic/{token}").status_code == 200
        (row,) = _rows("login")
        assert row["actor_id"] == actor_id and row["detail"] == {"method": "magic_link"}

    def test_opening_an_account(self):
        admin, _ = _as("admin")
        token = admin.post("/api/admin/invites", json={"role": "judge"}).json()["token"]
        r = TestClient(app).post(
            "/api/auth/signup",
            json={
                "token": token,
                "display_name": "New Judge",
                "password": "a-long-password",
                "email_override": "judge@example.com",
                "accept_terms": True,
            },
        )
        assert r.status_code == 200, r.text
        new = [r for r in _rows("login") if r["detail"]["method"] == "signup"]
        assert len(new) == 1 and new[0]["actor_name"] == "New Judge"
        assert new[0]["actor_kind"] == "judge"

    def test_a_participant_link_and_coming_back_to_it(self):
        staff, _ = _as("researcher")
        (person,) = _study(staff)
        token = person["sessions"][0]["token"]
        assert TestClient(app).post(f"/api/study/{token}").status_code == 200
        assert TestClient(app).post(f"/api/study/{token}").json()["resumed"] is True
        links = [r for r in _rows("login") if r["detail"]["method"].startswith("study_link")]
        assert [r["detail"]["method"] for r in links] == ["study_link", "study_link_resume"]
        # The participant appears under their code, never the name typed at enrolment.
        assert all(person["participant_code"] in r["actor_name"] for r in links)
        assert all("Ada" not in r["actor_name"] for r in links)

    def test_a_session_made_without_a_sign_in_page_says_so(self):
        """A session minted by a script on the server is in the log too."""
        actor_id = _actor("admin")
        auth.create_session(actor_id)
        (row,) = _rows("login")
        assert row["detail"] == {"method": "direct"}
        assert "on the server itself" in row["summary"]

    def test_a_fault_in_the_log_does_not_lock_people_out(self, monkeypatch, caplog):
        actor_id = _actor("admin")
        email = pdb.find_actor_by_id(_con(), actor_id)["email"]

        def broken(*args, **kwargs):
            raise RuntimeError("disk full")

        monkeypatch.setattr(audit_log, "record", broken)
        with caplog.at_level("ERROR", logger="elenchus.audit_log"):
            r = TestClient(app).post("/api/auth/login", json={"email": email, "password": "pw"})
        assert r.status_code == 200
        assert any(
            "could not be written to the audit log" in rec.message for rec in caplog.records
        )
        categories = [c[0] for c in _con().execute("SELECT category FROM alerts").fetchall()]
        assert "audit_log.write_failed" in categories

    def test_every_place_a_session_is_made_writes_the_row(self):
        """`pdb.create_auth_session` is the only way a session comes to
        exist. Each call to it must be followed by `record_login`; a new
        call site that forgets is a sign-in nobody can see."""
        sites = []
        for path in sorted(SRC.rglob("*.py")):
            lines = path.read_text().splitlines()
            for i, line in enumerate(lines):
                if "create_auth_session(" in line and "def create_auth_session" not in line:
                    following = "\n".join(lines[i : i + 4])
                    assert "audit_log.record_login(" in following, f"{path.name}:{i + 1}"
                    sites.append(path.name)
        assert sorted(sites) == ["auth.py", "invites.py"]


# ─── Exports ─────────────────────────────────────────────────────────


class TestStudyExports:
    def test_making_one(self):
        staff, staff_id = _as("researcher", "Rosa")
        name = _export(staff)
        (row,) = _rows("export_made")
        assert row["actor_id"] == staff_id and row["actor_name"] == "Rosa"
        assert row["subject"] == name and row["study_id"] == "PILOT"
        path = os.path.join(_data_dir(), "exports", name)
        assert row["detail"]["sha256"] == hashlib.sha256(Path(path).read_bytes()).hexdigest()
        assert row["detail"]["size_bytes"] == os.path.getsize(path)
        assert row["detail"]["kind"] == "study" and row["detail"]["sessions_exported"] == 1
        assert row["detail"]["names_key"] == name.replace(".tar.gz", ".pseudonyms.json")
        assert name in row["summary"] and "1 session(s)" in row["summary"]

    def test_downloading_one(self):
        staff, staff_id = _as("researcher")
        name = _export(staff)
        assert staff.get(f"/api/admin/study/PILOT/exports/{name}").status_code == 200
        assert staff.get(f"/api/admin/study/PILOT/exports/{name}").status_code == 200
        rows = _rows("export_downloaded")
        assert len(rows) == 2  # every download, not the first
        assert all(r["actor_id"] == staff_id and r["subject"] == name for r in rows)
        assert rows[0]["study_id"] == "PILOT" and rows[0]["detail"]["size_bytes"] > 0

    def test_listing_exports_is_not_an_export(self):
        staff, _ = _as("researcher")
        _export(staff)
        staff.get("/api/admin/study/PILOT/exports")
        assert _rows("export_downloaded") == []

    def test_what_was_refused_or_not_found_leaves_nothing(self):
        staff, _ = _as("researcher")
        name = _export(staff)
        user, _ = _as("user")
        assert user.get(f"/api/admin/study/PILOT/exports/{name}").status_code == 403
        assert TestClient(app).get(f"/api/admin/study/PILOT/exports/{name}").status_code == 401
        assert staff.get("/api/admin/study/PILOT/exports/nothing.tar.gz").status_code == 404
        assert staff.get(f"/api/admin/study/PILOT/exports/{name}/pseudonyms").status_code == 403
        assert _rows("export_downloaded") == [] and _rows("key_downloaded") == []

    def test_no_row_no_file(self, monkeypatch):
        staff, _ = _as("researcher")
        name = _export(staff)

        def broken(*args, **kwargs):
            raise RuntimeError("disk full")

        monkeypatch.setattr(audit_log, "record", broken)
        quiet = TestClient(app, raise_server_exceptions=False)
        quiet.cookies.update(staff.cookies)
        r = quiet.get(f"/api/admin/study/PILOT/exports/{name}")
        assert r.status_code == 500 and b"\x1f\x8b" not in r.content[:2]
        r = quiet.get("/api/admin/study/PILOT/participants")
        assert r.status_code == 500 and "Ada" not in r.text

    def test_an_export_that_cannot_be_logged_is_removed(self, monkeypatch, tmp_path):
        staff, _ = _as("researcher")
        _study(staff)
        real = audit_log.record

        def broken(con, **fields):
            if fields.get("action") == audit_log.EXPORT_MADE:
                raise RuntimeError("disk full")
            return real(con, **fields)

        monkeypatch.setattr(audit_log, "record", broken)
        with pytest.raises(RuntimeError, match="disk full"):
            study_export.export_study("PILOT", output_dir=str(tmp_path))
        assert os.listdir(tmp_path) == []

    def test_an_export_run_on_the_server_itself(self, tmp_path):
        staff, _ = _as("researcher")
        _study(staff)
        study_export.export_study("PILOT", output_dir=str(tmp_path))
        (row,) = _rows("export_made")
        assert row["actor_id"] is None and row["actor_name"] == audit_log.SERVER_ITSELF

    def test_the_archive_does_not_carry_the_audit_log(self):
        import io
        import tarfile

        staff, _ = _as("researcher", "Rosa Researcher")
        name = _export(staff)
        body = staff.get(f"/api/admin/study/PILOT/exports/{name}").content
        with tarfile.open(fileobj=io.BytesIO(body)) as tar:
            names = tar.getnames()
            text = b"".join(tar.extractfile(m).read() for m in tar.getmembers() if m.isfile())
        assert not any("audit" in n for n in names)
        assert b"Rosa Researcher" not in text


class TestTheKey:
    def test_downloading_the_names_key(self):
        staff, _ = _as("researcher")
        name = _export(staff)
        admin, admin_id = _as("admin", "Brad")
        r = admin.get(f"/api/admin/study/PILOT/exports/{name}/pseudonyms")
        assert r.status_code == 200 and "Ada Lovelace" in r.text
        (row,) = _rows("key_downloaded")
        assert row["actor_id"] == admin_id and row["actor_name"] == "Brad"
        assert row["subject"] == name.replace(".tar.gz", ".pseudonyms.json")
        assert row["study_id"] == "PILOT" and row["detail"]["for_export"] == name
        assert row["action_label"] == "downloaded the key from codes to names"
        # The log says that the key was taken, and holds none of it.
        dump = str(_con().execute("SELECT * FROM audit_log").fetchall())
        assert "Ada Lovelace" not in dump

    def test_opening_the_participant_list_is_a_view_of_the_key(self):
        staff, staff_id = _as("researcher", "Rosa")
        _study(staff, names=("Ada Lovelace", "Grace Hopper"))
        r = staff.get("/api/admin/study/PILOT/participants")
        assert r.status_code == 200 and "Grace Hopper" in r.text
        (row,) = _rows("register_viewed")
        assert row["actor_id"] == staff_id and row["study_id"] == "PILOT"
        assert row["subject"] == audit_log.REGISTER_SUBJECT
        assert row["detail"] == {"participants": 2}
        assert row["summary"] == "2 participant(s), names beside codes"

    def test_the_page_reloading_does_not_fill_the_log(self):
        staff, _ = _as("researcher")
        _study(staff)
        for _ in range(5):
            assert staff.get("/api/admin/study/PILOT/participants").status_code == 200
        assert len(_rows("register_viewed")) == 1
        other, other_id = _as("admin")
        other.get("/api/admin/study/PILOT/participants")
        assert [r["actor_id"] for r in _rows("register_viewed")][-1] == other_id
        assert len(_rows("register_viewed")) == 2

    def test_an_hour_later_it_is_entered_again(self, monkeypatch):
        staff, _ = _as("researcher")
        _study(staff)
        staff.get("/api/admin/study/PILOT/participants")
        later = audit_log.now_utc() + timedelta(minutes=61)
        monkeypatch.setattr(audit_log, "now_utc", lambda: later)
        staff.get("/api/admin/study/PILOT/participants")
        assert len(_rows("register_viewed")) == 2

    def test_a_list_with_nobody_on_it_shows_no_names(self):
        staff, _ = _as("researcher")
        assert staff.put("/api/admin/study/EMPTY/config", json=CONFIG).status_code == 200
        assert staff.get("/api/admin/study/EMPTY/participants").json()["participants"] == []
        assert _rows("register_viewed") == []


class TestResearchExports:
    def test_made_downloaded_and_its_key(self):
        owner, _ = _as("user", "Owner")
        assert owner.post("/api/sessions", json={"name": "tide notes"}).status_code == 200
        get_registry().get("tide notes").commit("Spring tides follow a new moon")
        owner.put("/api/auth/research-use", json={"research_use": True})
        admin, admin_id = _as("admin", "Brad")
        r = admin.post("/api/admin/research-export")
        assert r.status_code == 200, r.text
        name = r.json()["name"]
        assert admin.get(f"/api/admin/research-exports/{name}").status_code == 200
        assert admin.get(f"/api/admin/research-exports/{name}/pseudonyms").status_code == 200

        (made,) = _rows("export_made")
        assert made["actor_id"] == admin_id and made["subject"] == name
        assert made["study_id"] is None and made["detail"]["kind"] == "research"
        assert made["detail"]["accounts"] == 1 and made["detail"]["dialectics"] == 1
        path = os.path.join(research_export.exports_dir(_data_dir()), name)
        assert made["detail"]["sha256"] == hashlib.sha256(Path(path).read_bytes()).hexdigest()
        assert "1 account(s), 1 dialectic(s)" in made["summary"]
        (down,) = _rows("export_downloaded")
        assert down["subject"] == name and down["detail"]["kind"] == "research"
        (key,) = _rows("key_downloaded")
        assert key["subject"] == name.replace(".tar.gz", ".pseudonyms.json")
        assert key["detail"]["for_export"] == name and key["actor_id"] == admin_id


# ─── Uploads ─────────────────────────────────────────────────────────


class TestUploads:
    def test_a_provider_report(self):
        admin, admin_id = _as("admin", "Brad")
        r = admin.post("/api/admin/costs/provider-report", json=_report())
        assert r.status_code == 200, r.text
        (row,) = _rows("upload")
        assert row["actor_id"] == admin_id and row["subject"] == "provider usage report"
        assert row["detail"]["covers"] == "2026-10-01 to 2026-10-31"
        assert row["detail"]["import_id"] == r.json()["import_id"]
        assert row["summary"] == "provider usage report — 2026-10-01 to 2026-10-31"

    def test_a_file_that_is_refused_was_not_uploaded(self):
        admin, _ = _as("admin")
        r = admin.post("/api/admin/costs/provider-report", json=_report(format="something-else"))
        assert r.status_code == 422
        assert _rows("upload") == []


# ─── Reading it ──────────────────────────────────────────────────────


class TestTheRoute:
    def test_administrators_only(self):
        assert TestClient(app).get("/api/admin/audit-log").status_code == 401
        for kind in ("user", "judge", "researcher"):
            c, _ = _as(kind)
            assert c.get("/api/admin/audit-log").status_code == 403, kind
        admin, _ = _as("admin")
        assert admin.get("/api/admin/audit-log").status_code == 200

    def test_what_an_administrator_reads(self):
        staff, staff_id = _as("researcher", "Rosa")
        name = _export(staff)
        staff.get("/api/admin/study/PILOT/participants")
        staff.get(f"/api/admin/study/PILOT/exports/{name}")
        admin, admin_id = _as("admin", "Brad")
        admin.get(f"/api/admin/study/PILOT/exports/{name}/pseudonyms")
        body = admin.get("/api/admin/audit-log").json()
        assert body["total"] == len(body["entries"]) and body["since_utc"]
        assert body["view_window_minutes"] == 60
        counts = {g["key"]: g["count"] for g in body["groups"]}
        assert counts["exports"] == 2 and counts["key_views"] == 2 and counts["uploads"] == 0
        assert counts["logins"] >= 3  # two staff and the participant
        assert [g["label"] for g in body["groups"]] == [
            "Sign-ins",
            "Exports",
            "Views of the key",
            "Uploads",
        ]
        newest = body["entries"][0]
        assert newest["action"] == "key_downloaded" and newest["actor_name"] == "Brad"
        assert set(newest) >= {"at_utc", "actor_kind", "action_label", "subject", "summary"}
        keys = admin.get("/api/admin/audit-log?group=key_views").json()["entries"]
        assert [e["action"] for e in keys] == ["key_downloaded", "register_viewed"]
        assert {e["actor_id"] for e in keys} == {admin_id, staff_id}

    def test_paging_and_a_bad_filter(self):
        admin, _ = _as("admin")
        for i in range(5):
            audit_log.record(_con(), action=audit_log.UPLOAD, subject=f"file-{i}")
        first = admin.get("/api/admin/audit-log?group=uploads&limit=2").json()["entries"]
        rest = admin.get(
            f"/api/admin/audit-log?group=uploads&limit=10&before_id={first[-1]['id']}"
        ).json()["entries"]
        assert [e["subject"] for e in first + rest] == [f"file-{i}" for i in (4, 3, 2, 1, 0)]
        r = admin.get("/api/admin/audit-log?group=secrets")
        assert r.status_code == 422 and "user_message" in r.json()["detail"]

    def test_reading_the_log_writes_nothing(self):
        admin, _ = _as("admin")
        before = audit_log.summary(_con())["total"]
        for _ in range(3):
            admin.get("/api/admin/audit-log")
        assert audit_log.summary(_con())["total"] == before


class TestNothingChangesARow:
    def test_no_statement_in_the_package_updates_or_deletes_one(self):
        """Append-only is a property of the code: there is no route, no
        function and no migration that rewrites or removes a row."""
        pattern = re.compile(
            r"(UPDATE\s+audit_log|DELETE\s+FROM\s+audit_log|DROP\s+TABLE\s+(IF\s+EXISTS\s+)?audit_log|TRUNCATE\s+audit_log)",
            re.I,
        )
        offenders = [
            f"{path.relative_to(SRC)}"
            for path in sorted(SRC.rglob("*"))
            if path.suffix in {".py", ".sql"} and pattern.search(path.read_text())
        ]
        assert offenders == []

    def test_the_table(self):
        cols = {
            r[0]: (r[1], r[2])
            for r in _con()
            .execute(
                "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                "WHERE table_name = 'audit_log'"
            )
            .fetchall()
        }
        assert set(cols) == {
            "id",
            "at_utc",
            "actor_id",
            "actor_name",
            "actor_kind",
            "action",
            "subject",
            "study_id",
            "detail",
        }
        assert cols["at_utc"] == ("TIMESTAMP", "NO") and cols["action"] == ("VARCHAR", "NO")
        assert cols["actor_id"][1] == "YES"  # an act on the server itself has no account

    def test_it_is_in_a_backup_and_comes_back_from_one(self, tmp_path):
        from elenchus import backup, restore

        audit_log.record(_con(), action=audit_log.UPLOAD, subject="kept.json")
        res = backup.make_backup(_data_dir(), str(tmp_path / "out"))
        into = tmp_path / "restored"
        report = restore.restore_archive(res["archive"], into=str(into))
        assert report["ok"] is True
        import duckdb

        con = duckdb.connect(str(into / "platform.duckdb"), read_only=True)
        try:
            rows = con.execute("SELECT action, subject FROM audit_log").fetchall()
        finally:
            con.close()
        assert ("upload", "kept.json") in rows
