"""Tests for the interview transcript upload (interview_transcripts.py,
platform migration 0029).

What the study's plan asks of it: the transcript of a participant's
interview reaches the server through the application, the interviewer
confirms that the audio is deleted (within 72 hours), every upload is
logged with user and time — and the text, which identifies the person,
is read by administrators only and never travels in an export.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import tarfile
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from elenchus import audit_log, auth, notice
from elenchus import interview_transcripts as it
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

CONFIG = {
    "topic_a_title": "Occurrence and its relatives in Darwin Core",
    "topic_a_brief": "Occurrence, Organism, Event, MaterialSample.",
    "topic_b_title": "Taxon concepts and names",
    "topic_b_brief": "Name, taxon concept, usage, circumscription.",
    "min_gap_hours": 0,
}

# A transcript with a sentence nobody else would write, so a leak shows.
MARKER = "the heron stood on the weir all morning"
TRANSCRIPT = (
    "INTERVIEWER: Thinking back over both sessions, how would you describe the "
    "difference between them to a colleague?\n"
    f"PARTICIPANT: In the structured one I kept being asked what followed. Once {MARKER}, "
    "and I realised I had been assuming the opposite. The chat session was quicker and "
    "I trusted the text less. If a colleague challenged a sentence I could retrace the "
    "structured one and not the other.\n"
    "INTERVIEWER: Which would you pick for a third introduction?\n"
    "PARTICIPANT: The structured one for a topic I know, the chat for one I do not.\n"
)
TODAY = date.today().isoformat()


def _con():
    return get_registry().platform_con()


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "interview_transcripts",
            "audit_log",
            "study_texts",
            "participant_session_tokens",
            "study_participants",
            "study_configs",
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
    exports = os.path.join(os.path.dirname(reg.platform_path), "exports")
    if os.path.isdir(exports):
        for name in os.listdir(exports):
            with contextlib.suppress(OSError):
                os.remove(os.path.join(exports, name))
    yield


def _as(kind: str, name: str | None = None) -> tuple[TestClient, int]:
    actor_id = pdb.create_actor(
        _con(),
        kind=kind,
        email=f"{kind}-{os.urandom(3).hex()}@example.com",
        display_name=name or kind.title(),
        password_hash=auth.hash_password("pw"),
    )
    with get_registry().platform_lock:
        pdb.record_terms_acceptance(_con(), actor_id, notice.NOTICE_VERSION)
    c = TestClient(app)
    c.cookies.set(auth.SESSION_COOKIE, auth.create_session(actor_id))
    return c, actor_id


def _study(client: TestClient, study: str = "PILOT", names=("Ada Lovelace",)) -> list[dict]:
    assert client.put(f"/api/admin/study/{study}/config", json=CONFIG).status_code == 200
    out = []
    for name in names:
        r = client.post(f"/api/admin/study/{study}/participants", json={"display_name": name})
        assert r.status_code == 200, r.text
        out.append(r.json())
    return out


def _upload(client: TestClient, person: dict, study: str = "PILOT", **over):
    body = {
        "participant_id": person["id"],
        "interview_date": TODAY,
        "content": TRANSCRIPT,
        **over,
    }
    return client.post(f"/api/admin/study/{study}/transcripts", json=body)


def _listed(client: TestClient, study: str = "PILOT") -> list[dict]:
    r = client.get(f"/api/admin/study/{study}/transcripts")
    assert r.status_code == 200, r.text
    return r.json()["transcripts"]


def _audit(action: str | None = None) -> list[dict]:
    rows = list(reversed(audit_log.list_entries(_con(), limit=5000)))
    return [r for r in rows if action is None or r["action"] == action]


# ─── Uploading ───────────────────────────────────────────────────────


class TestUpload:
    def test_the_transcript_is_stored_under_the_participant(self):
        admin, admin_id = _as("admin", "Steve")
        (ada,) = _study(admin)
        r = _upload(admin, ada)
        assert r.status_code == 200, r.text
        t = r.json()["transcript"]
        assert t["participant_id"] == ada["id"]
        assert t["participant_code"] == ada["participant_code"]
        assert t["interview_date"] == TODAY and t["uploaded_by"] == "Steve"
        assert t["word_count"] == len(TRANSCRIPT.split())
        assert t["sha256"] == hashlib.sha256(TRANSCRIPT.encode()).hexdigest()
        assert t["size_bytes"] == len(TRANSCRIPT.encode())
        assert t["removed"] is False and t["uploaded_at_utc"].endswith("Z")
        stored = (
            _con()
            .execute("SELECT content FROM interview_transcripts WHERE id = ?", [t["id"]])
            .fetchone()[0]
        )
        assert stored == TRANSCRIPT

    def test_the_list_never_carries_the_text_or_the_name(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        _upload(admin, ada)
        body = admin.get("/api/admin/study/PILOT/transcripts").text
        assert MARKER not in body and "INTERVIEWER" not in body
        assert "Ada Lovelace" not in body
        assert "content" not in _listed(admin)[0]

    def test_windows_line_endings_are_made_uniform(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        r = _upload(admin, ada, content=TRANSCRIPT.replace("\n", "\r\n"))
        assert r.status_code == 200
        assert r.json()["transcript"]["sha256"] == hashlib.sha256(TRANSCRIPT.encode()).hexdigest()

    def test_one_transcript_per_participant(self):
        admin, _ = _as("admin")
        ada, grace = _study(admin, names=("Ada Lovelace", "Grace Hopper"))
        assert _upload(admin, ada).status_code == 200
        r = _upload(admin, ada)
        assert r.status_code == 409 and r.json()["detail"]["status"] == "transcript_exists"
        assert "remove that one first" in r.json()["detail"]["user_message"]
        assert _upload(admin, grace).status_code == 200  # someone else's is their own
        assert len(_listed(admin)) == 2

    @pytest.mark.parametrize(
        "content, says",
        [
            ("", "empty"),
            ("   \n\n ", "empty"),
            ("too short to be an interview", "too short"),
            ("RIFF\x00\x00WAVEfmt " + "word " * 80, "not a plain-text file"),
            ("�" * 400 + " word" * 80, "not a plain-text file"),
            ("word " * (it.MAX_CHARS // 5 + 10), "too large"),
        ],
    )
    def test_what_is_not_a_transcript_is_refused_with_a_reason(self, content, says):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        r = _upload(admin, ada, content=content)
        assert r.status_code == 422, r.text
        assert says in r.json()["detail"]["user_message"]
        assert _listed(admin) == [] and _audit("upload") == []

    @pytest.mark.parametrize(
        "when, says",
        [
            ("yesterday", "YYYY-MM-DD"),
            ("12/03/2027", "YYYY-MM-DD"),
            ((date.today() + timedelta(days=5)).isoformat(), "in the future"),
            ((date.today() - timedelta(days=500)).isoformat(), "more than a year ago"),
        ],
    )
    def test_the_interview_date_has_to_make_sense(self, when, says):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        r = _upload(admin, ada, interview_date=when)
        assert r.status_code == 422 and says in r.json()["detail"]["user_message"]

    def test_the_participant_has_to_be_in_that_study(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin, "PILOT")
        (other,) = _study(admin, "OTHER", names=("Grace Hopper",))
        assert _upload(admin, other, study="PILOT").status_code == 404
        assert _upload(admin, {"id": 999999}).status_code == 404
        assert _upload(admin, ada).status_code == 200

    def test_a_hidden_sequence_does_not_stop_an_upload_or_show_in_it(self):
        """The transcript list is about interviews, not allocation: it
        carries no condition, topic or cell for anyone."""
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        t = _upload(admin, ada).json()["transcript"]
        assert not {"first_condition", "first_topic", "condition", "sequence"} & set(t)


# ─── The audio ───────────────────────────────────────────────────────


class TestAudioDeletion:
    def test_confirmed_at_upload(self):
        admin, admin_id = _as("admin", "Steve")
        (ada,) = _study(admin)
        t = _upload(admin, ada, audio_deleted=True).json()["transcript"]
        assert t["audio_deleted"] is True and t["audio_deleted_by"] == "Steve"
        assert t["audio_deleted_at_utc"] and t["statement_version"] == it.STATEMENT_VERSION
        assert t["audio_overdue"] is False

    def test_confirmed_afterwards_by_whoever_deleted_it(self):
        admin, _ = _as("admin", "Brad")
        steve, _ = _as("admin", "Steve")
        (ada,) = _study(admin)
        t = _upload(admin, ada).json()["transcript"]
        assert t["audio_deleted"] is False and t["audio_deleted_by"] is None
        assert t["audio_due"] == (date.today() + timedelta(days=3)).isoformat()
        url = f"/api/admin/study/PILOT/transcripts/{t['id']}/audio-deleted"
        r = steve.post(url, json={"confirmed": False})
        assert r.status_code == 422 and _listed(admin)[0]["audio_deleted"] is False
        r = steve.post(url, json={"confirmed": True})
        assert r.status_code == 200, r.text
        done = r.json()["transcript"]
        assert done["audio_deleted"] is True and done["audio_deleted_by"] == "Steve"
        assert done["uploaded_by"] == "Brad"
        assert done["statement_version"] == it.STATEMENT_VERSION
        again = steve.post(url, json={"confirmed": True})
        assert again.status_code == 409
        assert again.json()["detail"]["status"] == "already_confirmed"

    def test_seventy_two_hours_and_then_it_is_overdue(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        held = (date.today() - timedelta(days=4)).isoformat()
        t = _upload(admin, ada, interview_date=held).json()["transcript"]
        assert t["audio_overdue"] is True
        assert t["audio_due"] == (date.today() - timedelta(days=1)).isoformat()
        con = _con()
        on_the_last_day = it.list_for_study(con, "PILOT", today=date.today() - timedelta(days=1))
        assert on_the_last_day[0]["audio_overdue"] is False
        admin.post(
            f"/api/admin/study/PILOT/transcripts/{t['id']}/audio-deleted", json={"confirmed": True}
        )
        assert _listed(admin)[0]["audio_overdue"] is False

    def test_the_statement_is_what_the_page_shows(self):
        admin, _ = _as("admin")
        _study(admin)
        body = admin.get("/api/admin/study/PILOT/transcripts").json()
        assert body["statement"] == {"version": it.STATEMENT_VERSION, "text": it.STATEMENT}
        assert body["audio_deletion_hours"] == 72
        for phrase in ("audio recording", "every local copy", "trash", "synced"):
            assert phrase in it.STATEMENT

    def test_the_statement_and_its_version_move_together(self):
        """Each confirmation is stamped with the version of the words that
        were confirmed. Changing a word means bumping STATEMENT_VERSION —
        and then this pin."""
        digest = hashlib.sha256(it.STATEMENT.encode()).hexdigest()
        assert (it.STATEMENT_VERSION, digest[:16]) == ("1", "d3fdad0c2e56f185")


# ─── Reading and removing ────────────────────────────────────────────


class TestDownload:
    def test_an_administrator_gets_the_text_as_a_file_named_by_code(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        t = _upload(admin, ada).json()["transcript"]
        r = admin.get(f"/api/admin/study/PILOT/transcripts/{t['id']}")
        assert r.status_code == 200 and r.text == TRANSCRIPT
        assert r.headers["content-type"].startswith("text/plain")
        disposition = r.headers["content-disposition"]
        assert f"interview-PILOT-{ada['participant_code']}-{TODAY}.txt" in disposition
        assert "Ada" not in disposition and "Lovelace" not in disposition
        assert r.headers["cache-control"] == "no-store"

    def test_not_from_another_study_and_not_one_that_is_not_there(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        _study(admin, "OTHER", names=("Grace Hopper",))
        t = _upload(admin, ada).json()["transcript"]
        assert admin.get(f"/api/admin/study/OTHER/transcripts/{t['id']}").status_code == 404
        assert admin.get("/api/admin/study/PILOT/transcripts/424242").status_code == 404


class TestRemove:
    def test_the_text_goes_and_the_row_says_what_happened(self):
        admin, _ = _as("admin", "Steve")
        (ada,) = _study(admin)
        t = _upload(admin, ada).json()["transcript"]
        url = f"/api/admin/study/PILOT/transcripts/{t['id']}/remove"
        r = admin.post(url, json={"reason": "no"})
        assert r.status_code == 422 and _listed(admin)[0]["removed"] is False
        r = admin.post(url, json={"reason": "Uploaded under the wrong participant."})
        assert r.status_code == 200, r.text
        gone = r.json()["transcript"]
        assert gone["removed"] is True and gone["removed_by"] == "Steve"
        assert gone["removed_reason"] == "Uploaded under the wrong participant."
        assert gone["sha256"] == t["sha256"] and gone["word_count"] == t["word_count"]
        # Nothing of the text is left anywhere in the platform database.
        dump = str(_con().execute("SELECT * FROM interview_transcripts").fetchall())
        assert MARKER not in dump
        assert admin.get(f"/api/admin/study/PILOT/transcripts/{t['id']}").status_code == 409
        assert admin.post(url, json={"reason": "Trying to remove it twice."}).status_code == 409
        confirm = admin.post(
            f"/api/admin/study/PILOT/transcripts/{t['id']}/audio-deleted", json={"confirmed": True}
        )
        assert confirm.status_code == 409

    def test_then_the_right_file_can_be_uploaded(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        first = _upload(admin, ada).json()["transcript"]
        admin.post(
            f"/api/admin/study/PILOT/transcripts/{first['id']}/remove",
            json={"reason": "The participant asked for a passage to be taken out."},
        )
        edited = TRANSCRIPT.replace(MARKER, "[removed at the participant's request]")
        second = _upload(admin, ada, content=edited)
        assert second.status_code == 200, second.text
        rows = _listed(admin)
        assert [r["removed"] for r in rows] == [True, False]
        r = admin.get(f"/api/admin/study/PILOT/transcripts/{second.json()['transcript']['id']}")
        assert MARKER not in r.text and "[removed at the participant's request]" in r.text

    def test_a_removed_transcript_is_never_overdue(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        held = (date.today() - timedelta(days=10)).isoformat()
        t = _upload(admin, ada, interview_date=held).json()["transcript"]
        assert t["audio_overdue"] is True
        admin.post(
            f"/api/admin/study/PILOT/transcripts/{t['id']}/remove",
            json={"reason": "Uploaded under the wrong participant."},
        )
        assert _listed(admin)[0]["audio_overdue"] is False


# ─── Who ─────────────────────────────────────────────────────────────


class TestAdministratorsOnly:
    def test_every_route_for_everyone_else(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        t = _upload(admin, ada).json()["transcript"]
        base = "/api/admin/study/PILOT/transcripts"
        attempts = [
            ("get", base, None),
            ("post", base, {"participant_id": ada["id"], "interview_date": TODAY, "content": "x"}),
            ("get", f"{base}/{t['id']}", None),
            ("post", f"{base}/{t['id']}/audio-deleted", {"confirmed": True}),
            ("post", f"{base}/{t['id']}/remove", {"reason": "Because I should not be able to."}),
        ]
        anon = TestClient(app)
        for method, url, body in attempts:
            r = getattr(anon, method)(url, **({"json": body} if body else {}))
            assert r.status_code == 401, (method, url)
        for kind in ("researcher", "judge", "user"):
            c, _ = _as(kind)
            for method, url, body in attempts:
                r = getattr(c, method)(url, **({"json": body} if body else {}))
                assert r.status_code == 403, (kind, method, url)
                assert MARKER not in r.text
        (row,) = _listed(admin)
        assert row["removed"] is False and row["audio_deleted"] is False

    def test_a_participant_cannot_reach_their_own_or_anyone_elses(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        t = _upload(admin, ada).json()["transcript"]
        participant = TestClient(app)
        assert participant.post(f"/api/study/{ada['sessions'][0]['token']}").status_code == 200
        r = participant.get(f"/api/admin/study/PILOT/transcripts/{t['id']}")
        assert r.status_code == 403 and MARKER not in r.text

    def test_the_roster_a_researcher_sees_says_nothing_of_interviews(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        _upload(admin, ada)
        researcher, _ = _as("researcher")
        body = researcher.get("/api/admin/study/PILOT/participants").text
        assert "transcript" not in body and "interview" not in body and MARKER not in body


# ─── The audit log ───────────────────────────────────────────────────


class TestAudit:
    def test_upload_download_and_removal_are_each_entered(self):
        admin, admin_id = _as("admin", "Steve")
        (ada,) = _study(admin)
        code = ada["participant_code"]
        t = _upload(admin, ada, audio_deleted=True).json()["transcript"]
        admin.get(f"/api/admin/study/PILOT/transcripts/{t['id']}")
        admin.post(
            f"/api/admin/study/PILOT/transcripts/{t['id']}/remove",
            json={"reason": "Uploaded under the wrong participant."},
        )
        (up,) = _audit("upload")
        assert up["actor_id"] == admin_id and up["actor_name"] == "Steve"
        assert up["subject"] == f"interview transcript {code}" and up["study_id"] == "PILOT"
        assert up["detail"]["kind"] == "interview_transcript"
        assert up["detail"]["sha256"] == t["sha256"] and up["detail"]["words"] == t["word_count"]
        assert up["detail"]["audio_deletion_confirmed"] is True
        assert up["summary"] == f"interview transcript {code} — {t['word_count']} words"
        (down,) = _audit("transcript_downloaded")
        assert down["subject"] == f"interview transcript {code}"
        assert down["action_label"] == "downloaded an interview transcript"
        (removed,) = _audit("upload_removed")
        assert removed["action_label"] == "removed an uploaded file"
        assert removed["detail"]["transcript_id"] == t["id"]
        groups = {g["key"]: g["count"] for g in audit_log.summary(_con())["groups"]}
        assert groups["uploads"] == 2 and groups["exports"] == 1

    def test_the_log_holds_the_code_and_none_of_the_name_text_or_reason(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        t = _upload(admin, ada).json()["transcript"]
        admin.get(f"/api/admin/study/PILOT/transcripts/{t['id']}")
        admin.post(
            f"/api/admin/study/PILOT/transcripts/{t['id']}/remove",
            json={"reason": "Ada wrote to say she wants it withdrawn."},
        )
        dump = str(_con().execute("SELECT * FROM audit_log").fetchall())
        assert "Ada" not in dump and "Lovelace" not in dump
        assert MARKER not in dump and "wants it withdrawn" not in dump
        assert ada["participant_code"] in dump

    def test_listing_and_confirming_are_not_log_entries(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        t = _upload(admin, ada).json()["transcript"]
        before = len(_audit())
        admin.get("/api/admin/study/PILOT/transcripts")
        admin.post(
            f"/api/admin/study/PILOT/transcripts/{t['id']}/audio-deleted", json={"confirmed": True}
        )
        assert len(_audit()) == before  # the confirmation is on the transcript's own row

    def test_no_row_no_upload_no_download_no_removal(self, monkeypatch):
        admin, _ = _as("admin")
        ada, grace = _study(admin, names=("Ada Lovelace", "Grace Hopper"))
        t = _upload(admin, ada).json()["transcript"]

        def broken(*args, **kwargs):
            raise RuntimeError("disk full")

        monkeypatch.setattr(audit_log, "record", broken)
        quiet = TestClient(app, raise_server_exceptions=False)
        quiet.cookies.update(admin.cookies)
        assert _upload(quiet, grace).status_code == 500
        r = quiet.get(f"/api/admin/study/PILOT/transcripts/{t['id']}")
        assert r.status_code == 500 and MARKER not in r.text
        r = quiet.post(
            f"/api/admin/study/PILOT/transcripts/{t['id']}/remove",
            json={"reason": "Uploaded under the wrong participant."},
        )
        assert r.status_code == 500
        monkeypatch.undo()
        rows = _listed(admin)
        assert len(rows) == 1 and rows[0]["removed"] is False  # nothing half-done
        assert admin.get(f"/api/admin/study/PILOT/transcripts/{t['id']}").text == TRANSCRIPT
        assert (
            _upload(admin, grace).status_code == 200
        )  # and the database is not left mid-transaction


# ─── Where it does not go, and where it does ─────────────────────────


class TestWhereItGoes:
    def test_not_in_the_study_export(self):
        admin, _ = _as("admin")
        (ada,) = _study(admin)
        assert TestClient(app).post(f"/api/study/{ada['sessions'][0]['token']}").status_code == 200
        _upload(admin, ada)
        name = os.path.basename(admin.post("/api/admin/study/PILOT/export").json()["archive"])
        body = admin.get(f"/api/admin/study/PILOT/exports/{name}").content
        with tarfile.open(fileobj=io.BytesIO(body)) as tar:
            names = tar.getnames()
            text = b"".join(tar.extractfile(m).read() for m in tar.getmembers() if m.isfile())
        assert MARKER.encode() not in text
        # (`transcript.json` in a session's folder is the dialogue with the model.)
        assert not any("interview" in n for n in names)
        assert b"INTERVIEWER" not in text
        key = admin.get(f"/api/admin/study/PILOT/exports/{name}/pseudonyms").text
        assert MARKER not in key

    def test_in_a_backup_and_back_from_one(self, tmp_path):
        import duckdb

        from elenchus import backup, restore

        admin, _ = _as("admin")
        (ada,) = _study(admin)
        _upload(admin, ada, audio_deleted=True)
        data_dir = os.path.dirname(get_registry().platform_path)
        res = backup.make_backup(data_dir, str(tmp_path / "out"))
        into = tmp_path / "restored"
        assert restore.restore_archive(res["archive"], into=str(into))["ok"] is True
        con = duckdb.connect(str(into / "platform.duckdb"), read_only=True)
        try:
            (row,) = con.execute(
                "SELECT content, audio_deleted_at_utc IS NOT NULL FROM interview_transcripts"
            ).fetchall()
        finally:
            con.close()
        assert row == (TRANSCRIPT, True)


class TestTheTable:
    def test_its_shape(self):
        cols = {
            r[0]: (r[1], r[2])
            for r in _con()
            .execute(
                "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                "WHERE table_name = 'interview_transcripts'"
            )
            .fetchall()
        }
        assert set(cols) == {
            "id",
            "study_id",
            "participant_id",
            "interview_date",
            "content",
            "size_bytes",
            "word_count",
            "sha256",
            "uploaded_by",
            "uploaded_at_utc",
            "audio_deleted_by",
            "audio_deleted_at_utc",
            "statement_version",
            "removed_by",
            "removed_at_utc",
            "removed_reason",
        }
        assert cols["interview_date"] == ("DATE", "NO") and cols["content"] == ("VARCHAR", "NO")
        assert cols["audio_deleted_at_utc"] == ("TIMESTAMP", "YES")
        assert cols["removed_at_utc"] == ("TIMESTAMP", "YES")
