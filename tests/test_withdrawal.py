"""Withdrawal (withdrawal.py, platform migration 0035).

The approved procedure: anyone may stop at any time; if someone stops,
the administrator asks whether what has been collected may be kept, and
if not it is deleted. A participant may ask for their data to be deleted
before open publication — their sessions, texts and records are then
removed from the study server — and a judge may have their ratings
deleted. Each withdrawal is logged.

The erasure is the one place a study's records are deleted through the
application, so what is tested is that it removes what it says, leaves
what it says, is an administrator's act with its target typed out, and
cannot be done by accident or half-done without saying so.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import pathlib
import tarfile

import pytest
from fastapi.testclient import TestClient

from elenchus import auth, consent, study_export, withdrawal
from elenchus import server as srv
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

CONFIG = {"topic_a_title": "Tides", "topic_b_title": "Clouds", "min_gap_hours": 0}
GOOD = {"coverage": 5, "correctness": 6, "concision": 4, "reasoning": 5}
WHY = {d: "A sentence that quotes the text." for d in GOOD}
# Words nobody else would write, so anything left behind shows.
NAME = "Ada Wilhelmina Lovelace-Byron"
SECRET = "zygomorphic-quokka"
FORM = json.dumps(
    {
        "version": "1",
        "date": "2026-12-11",
        "title": "A form",
        "sections": [
            {"statements": [{"key": "a", "required": True, "text": "I agree to take part."}]}
        ],
    }
)
TABLES = (
    "text_ratings",
    "text_assignments",
    "text_condition_guesses",
    "text_pair_rankings",
    "text_pair_assignments",
    "study_texts",
    "survey_responses",
    "session_log_entries",
    "session_deviations",
    "session_clock_adjustments",
)


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "withdrawals",
            "judge_consent_records",
            "consent_records",
            "consent_forms",
            "participant_pages",
            "interview_transcripts",
            *TABLES,
            "audit_log",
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
    exports = os.path.join(os.path.dirname(reg.platform_path), "exports")
    if os.path.isdir(exports):
        for name in os.listdir(exports):
            with contextlib.suppress(OSError):
                os.remove(os.path.join(exports, name))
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


def _count(table: str) -> int:
    return _con().execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def _enrol(staff: TestClient, name: str = NAME) -> dict:
    r = staff.post("/api/admin/study/WDR/participants", json={"display_name": name})
    assert r.status_code == 200, r.text
    return r.json()


def _session(link: str, *, finish: bool = True) -> tuple[TestClient, dict]:
    p = TestClient(app)
    assert p.post(f"/api/study/{link}").status_code == 200
    p.post("/api/study/session/begin-tutorial")
    s = p.post("/api/study/session/begin-task").json()
    p.put(
        "/api/study/session/text",
        json={"content": f"A draft with {SECRET}.", "trigger": "autosave"},
    )
    if finish:
        r = p.post("/api/study/session/finish", json={"content": f"A text with {SECRET} in it."})
        assert r.status_code == 200, r.text
        for state in ("surveyed", "complete"):
            p.post("/api/study/session/advance", json={"to_state": state})
    return p, s


def _whole_participant(staff: TestClient, name: str = NAME) -> dict:
    """Someone who has done both sessions, with a deviation, a paused
    clock and a session log on the way."""
    row = _enrol(staff, name)
    for planned in row["sessions"]:
        _p, s = _session(planned["token"], finish=False)
        staff.post(f"/api/admin/study/sessions/{s['id']}/clock/pause", json={})
        staff.post(f"/api/admin/study/sessions/{s['id']}/clock/resume")
        staff.post(
            f"/api/admin/study/sessions/{s['id']}/deviations",
            json={"kind": "other", "note": f"They mentioned {SECRET}."},
        )
        r = _p.post("/api/study/session/finish", json={"content": f"A text with {SECRET} in it."})
        assert r.status_code == 200, r.text
        for state in ("surveyed", "complete"):
            _p.post("/api/study/session/advance", json={"to_state": state})
        staff.post(
            f"/api/admin/study/sessions/{s['id']}/log",
            json={"consent_confirmed": True, "remarks": f"Said something about {SECRET}."},
        )
    return row


def _judged(staff: TestClient, judge: TestClient, judge_id: int) -> list[int]:
    r = staff.post("/api/admin/study/WDR/text-assignments", json={"judge_actor_id": judge_id})
    assert r.status_code == 200, r.text
    pair_ids = [p["pair_id"] for p in judge.get("/api/judge/pairs").json()["pairs"]]
    for pair_id in pair_ids:
        for label in ("A", "B"):
            r = judge.post(
                f"/api/judge/pairs/{pair_id}/rate",
                json={"label": label, "ratings": GOOD, "justifications": WHY},
            )
            assert r.status_code == 200, r.text
        judge.post(f"/api/judge/pairs/{pair_id}/rank", json={"preferred": "A"})
    for pair_id in pair_ids:
        for label in ("A", "B"):
            judge.post(
                "/api/judge/guesses",
                json={"pair_id": pair_id, "label": label, "guess": "unsure", "confidence": 2},
            )
    return pair_ids


def _withdraw(client: TestClient, pid: int, **body):
    return client.post(f"/api/admin/study/WDR/participants/{pid}/withdraw", json=body)


def _row(staff: TestClient, pid: int) -> dict:
    people = staff.get("/api/admin/study/WDR/participants").json()["participants"]
    return next(p for p in people if p["id"] == pid)


@pytest.fixture
def admin():
    client, _ = _as("admin", "Brad")
    assert client.put("/api/admin/study/WDR/config", json=CONFIG).status_code == 200
    return client


# ─── Stopping, with the data kept ────────────────────────────────────


class TestStopping:
    def test_a_session_under_way_is_closed_and_nothing_more_opens(self, admin, caplog):
        row = _enrol(admin)
        p, s = _session(row["sessions"][0]["token"], finish=False)
        with caplog.at_level(logging.WARNING, logger="elenchus.withdrawal"):
            r = _withdraw(admin, row["id"], data="kept", note="Stopped during session 1.")
        assert r.status_code == 200, r.text
        assert "Withdrawal recorded" in caplog.text and "data=kept" in caplog.text
        assert NAME not in caplog.text
        view = r.json()["participant"]
        assert view["withdrawn"]["data"] == "kept" and view["withdrawn"]["complete"] is True
        first, second = view["sessions"]
        assert first["session_state"] == "interrupted" and second["token_status"] == "voided"
        assert [d["kind"] for d in first["deviations"]] == ["interruption"]
        # The participant is out: no turn, no resume, no second session.
        assert p.get("/api/study/session").status_code == 404
        assert TestClient(app).post(f"/api/study/{row['sessions'][0]['token']}").status_code == 410
        assert TestClient(app).post(f"/api/study/{row['sessions'][1]['token']}").status_code == 410
        # What was collected stays.
        assert pdb.find_base(_con(), s["base_id"]) is not None
        assert view["display_name"] == NAME

    def test_their_page_says_so_and_offers_nothing(self, admin):
        admin.post("/api/admin/study/WDR/consent/form", json={"content": FORM})
        row = _enrol(admin)
        _withdraw(admin, row["id"], data="kept")
        page = TestClient(app).get(f"/api/participant/{row['page_token']}").json()
        assert page == {
            "withdrawn": {"data": "kept"},
            "consent": {"state": "not_required"},
            "sessions": [],
            "all_done": False,
            "material": None,
        }
        r = TestClient(app).post(
            f"/api/participant/{row['page_token']}/consent",
            json={"answers": {"a": True}, "typed_name": NAME},
        )
        assert r.status_code == 409 and r.json()["detail"]["status"] == "withdrawn"

    def test_nothing_is_scheduled_or_chased_afterwards(self, admin):
        admin.post("/api/admin/study/WDR/allocation-seed", json={"seed": "s", "planned_n": 8})
        admin.post("/api/admin/study/WDR/consent/form", json={"content": FORM})
        row = _enrol(admin)
        assert admin.get("/api/admin/study/WDR/participants").json()[
            "todo"
        ]  # consent is waited for
        _withdraw(admin, row["id"], data="kept")
        r = admin.post(f"/api/admin/study/WDR/participants/{row['id']}/schedule")
        assert r.status_code == 409 and r.json()["detail"]["status"] == "withdrawn"
        assert admin.get("/api/admin/study/WDR/participants").json()["todo"] == []

    def test_a_researcher_may_record_it_and_only_once(self, admin):
        staff, _ = _as("researcher", "Steve")
        row = _enrol(admin)
        assert _withdraw(staff, row["id"], data="kept").status_code == 200
        again = _withdraw(staff, row["id"], data="kept")
        assert again.status_code == 409 and again.json()["detail"]["status"] == "already_withdrawn"
        (entry,) = staff.get("/api/admin/study/WDR/withdrawals").json()["withdrawals"]
        assert (entry["participant_code"], entry["data"], entry["recorded_by_name"]) == (
            "P01", "kept", "Steve",
        )  # fmt: skip
        assert entry["complete"] is True and entry["erased"] is None

    def test_what_is_asked_of_the_request(self, admin):
        row = _enrol(admin)
        for body in (
            {"data": "gone"},
            {"data": "kept", "asked_on": "next week"},
            {"data": "kept", "asked_on": "2999-01-01"},
            {"data": "kept", "note": "x" * 501},
        ):
            r = _withdraw(admin, row["id"], **body)
            assert r.status_code == 422 and r.json()["detail"]["user_message"], body
        assert _count("withdrawals") == 0
        r = _withdraw(admin, row["id"], data="kept", asked_on="2026-12-01")
        assert (
            r.status_code == 200
            and r.json()["participant"]["withdrawn"]["asked_on"] == "2026-12-01"
        )
        for kind in ("user", "judge"):
            other, _ = _as(kind)
            assert _withdraw(other, row["id"], data="kept").status_code == 403, kind
        assert _withdraw(TestClient(app), row["id"], data="kept").status_code == 401
        assert _withdraw(admin, 99999, data="kept").status_code == 404


# ─── Erasing ─────────────────────────────────────────────────────────


class TestErasing:
    def test_it_is_an_administrators_act_with_the_code_typed_out(self, admin):
        staff, _ = _as("researcher")
        row = _whole_participant(admin)
        before = {t: _count(t) for t in TABLES}
        r = _withdraw(staff, row["id"], data="erased", confirm="P01")
        assert r.status_code == 403 and "administrator" in r.json()["detail"]["user_message"]
        for wrong in ("", "p01", "P02", NAME):
            r = _withdraw(admin, row["id"], data="erased", confirm=wrong)
            assert r.status_code == 422 and "'P01'" in r.json()["detail"]["user_message"], wrong
        assert {t: _count(t) for t in TABLES} == before and _count("withdrawals") == 0
        assert _row(admin, row["id"])["withdrawn"] is None

    def test_everything_their_sessions_produced_is_gone_and_only_theirs(self, admin, caplog):
        gone = _whole_participant(admin)
        stays = _whole_participant(admin, "Somebody Else")
        judge, judge_id = _as("judge", "Judge One")
        _judged(admin, judge, judge_id)
        r = admin.post(
            "/api/admin/study/WDR/transcripts",
            json={
                "participant_id": gone["id"],
                "interview_date": "2026-12-10",
                "content": " ".join([SECRET] * 60),
                "audio_deleted": True,
            },
        )
        assert r.status_code == 200, r.text
        export = admin.post("/api/admin/study/WDR/export")
        assert export.status_code == 200, export.text
        archive = admin.get("/api/admin/study/WDR/exports").json()["exports"][0]["name"]
        assert admin.get(f"/api/admin/study/WDR/exports/{archive}").status_code == 200
        con = _con()
        participant = pdb.find_study_participant(con, gone["id"])
        actors = withdrawal.session_actor_ids(con, participant)
        base_files = [
            get_registry().db_path(b["id"])
            for a in actors
            for b in pdb.list_bases_for_actor(con, a)
        ]
        assert len(base_files) == 4 and all(os.path.exists(f) for f in base_files)
        before = {t: _count(t) for t in TABLES}
        assert before["study_texts"] == 4 and before["text_ratings"] == 4

        with caplog.at_level(logging.WARNING):
            r = _withdraw(admin, gone["id"], data="erased", confirm="P01", asked_on="2026-12-09")
        assert r.status_code == 200, r.text
        assert "Erasure finished" in caplog.text and "Stored exports removed" in caplog.text
        assert NAME not in caplog.text and SECRET not in caplog.text
        body = r.json()
        state = body["participant"]["withdrawn"]
        assert (state["data"], state["complete"], state["asked_on"]) == (
            "erased",
            True,
            "2026-12-09",
        )
        removed = state["erased"]
        assert removed == {
            "pairs_unassigned": 0,
            "texts": 2,
            "questionnaires": 0,
            "session_log_entries": 2,
            "deviations": 2,
            "clock_records": 2,
            "interview_transcript": 1,
            "session_databases": 4,
            "stored_exports": 1,
            "sessions_closed": 0,
            "links_voided": 0,
        }
        # Their session records are gone — theirs, and only theirs — and
        # the panel's work on their texts is all still there.
        after = {t: _count(t) for t in TABLES}
        assert after == {
            **before,
            "session_log_entries": 2,
            "session_deviations": 2,
            "session_clock_adjustments": 2,
        }
        assert after["text_ratings"] == 4 and after["text_pair_rankings"] == 2
        # Each of their texts keeps its row — which text it was — and has no content.
        contents = con.execute("SELECT content FROM study_texts ORDER BY id").fetchall()
        assert sorted(c[0] == "" for c in contents) == [False, False, True, True]
        listing = admin.get("/api/admin/study/WDR/texts").json()
        assert sorted(t["erased"] for t in listing["texts"]) == [False, False, True, True]
        assert listing["pairs_available"] == 1  # nothing of theirs can be handed to a judge
        assert listing["judges"][0]["completed"] == 2  # what was rated still counts
        # The per-session databases and the archive made before are off the disk.
        assert not any(os.path.exists(f) for f in base_files)
        assert [b for a in actors for b in pdb.list_bases_for_actor(con, a)] == []
        assert admin.get("/api/admin/study/WDR/exports").json()["exports"] == []
        # The interview's text is wiped (its row and audit trail stay).
        assert con.execute("SELECT content FROM interview_transcripts").fetchall() == [("",)]
        # What identified them on the roster is gone; the code and the cell stay.
        row = _row(admin, gone["id"])
        assert row["display_name"] == "" and row["participant_code"] == "P01"
        assert (row["first_condition"], row["first_topic"]) == (
            gone["first_condition"], gone["first_topic"],
        )  # fmt: skip
        assert NAME not in json.dumps(admin.get("/api/admin/study/WDR/participants").json())
        assert [s["session_state"] for s in row["sessions"]] == ["complete", "complete"]
        # The other person is untouched, and the judge still has their pair —
        # and is not shown the erased one again.
        other = _row(admin, stays["id"])
        assert other["display_name"] == "Somebody Else" and other["withdrawn"] is None
        assert all(s["text_submitted"] for s in other["sessions"])
        (still,) = judge.get("/api/judge/pairs").json()["pairs"]
        gone_pair = con.execute(
            "SELECT id FROM text_pair_assignments WHERE participant_id = ?", [gone["id"]]
        ).fetchone()[0]
        assert still["pair_id"] != gone_pair
        r = judge.get(f"/api/judge/pairs/{gone_pair}")
        assert r.status_code == 409 and r.json()["detail"]["status"] == "erased"
        # Their page says so; the log has it; a second erasure has nothing to do.
        page = TestClient(app).get(f"/api/participant/{gone['page_token']}").json()
        assert page["withdrawn"] == {"data": "erased"} and page["sessions"] == []
        (entry,) = admin.get("/api/admin/study/WDR/withdrawals").json()["withdrawals"]
        assert entry["erased"] == removed and entry["days_to_erase"] >= 0
        assert _withdraw(admin, gone["id"], data="erased", confirm="P01").status_code == 409
        # Copies outside the server are named, so their holders can be told.
        (download,) = body["export_downloads"]
        assert download["by"] == "Brad" and archive in download["file"]

    def test_a_pair_nobody_had_begun_leaves_the_queue_and_one_begun_is_kept(self, admin):
        gone = _whole_participant(admin)
        fresh, fresh_id = _as("judge", "Not Started")
        begun, begun_id = _as("judge", "Half Way")
        for judge_id in (fresh_id, begun_id):
            r = admin.post(
                "/api/admin/study/WDR/text-assignments", json={"judge_actor_id": judge_id}
            )
            assert r.status_code == 200, r.text
        (pair,) = begun.get("/api/judge/pairs").json()["pairs"]
        r = begun.post(
            f"/api/judge/pairs/{pair['pair_id']}/rate",
            json={"label": "A", "ratings": GOOD, "justifications": WHY},
        )
        assert r.status_code == 200, r.text
        r = _withdraw(admin, gone["id"], data="erased", confirm="P01")
        assert r.json()["participant"]["withdrawn"]["erased"]["pairs_unassigned"] == 1
        # The judge who had not started has nothing left; the one who had keeps the rating.
        assert _count("text_pair_assignments") == 1 and _count("text_ratings") == 1
        for judge in (fresh, begun):
            queue = judge.get("/api/judge/pairs").json()
            assert queue["pairs"] == [] and queue["guessing"]["required"] == 0
        # Panel progress does not wait on a pair that can never be finished.
        assert admin.get("/api/admin/study/WDR/texts").json()["judges"] == []
        r = admin.post("/api/admin/study/WDR/text-assignments", json={"judge_actor_id": fresh_id})
        assert r.status_code == 200 and r.json()["created"] == 0

    def test_nothing_new_is_recorded_about_someone_erased(self, admin):
        """A deviation, a session log or a transcript added afterwards
        would put back what they asked to have removed."""
        row = _whole_participant(admin)
        session_id = _row(admin, row["id"])["sessions"][0]["session_id"]
        assert _withdraw(admin, row["id"], data="erased", confirm="P01").status_code == 200
        before = {t: _count(t) for t in TABLES} | {"transcripts": _count("interview_transcripts")}
        for r in (
            admin.post(
                f"/api/admin/study/sessions/{session_id}/deviations",
                json={"kind": "other", "note": "An afterthought."},
            ),
            admin.post(
                f"/api/admin/study/sessions/{session_id}/log", json={"consent_confirmed": True}
            ),
            admin.post(
                "/api/admin/study/WDR/transcripts",
                json={
                    "participant_id": row["id"],
                    "interview_date": "2026-12-10",
                    "content": " ".join(["word"] * 60),
                },
            ),
        ):
            assert r.status_code == 409 and r.json()["detail"]["status"] == "erased", r.text
        after = {t: _count(t) for t in TABLES} | {"transcripts": _count("interview_transcripts")}
        assert after == before

    def test_stopped_first_and_erased_later(self, admin):
        row = _enrol(admin)
        _session(row["sessions"][0]["token"], finish=False)
        assert _withdraw(admin, row["id"], data="kept").status_code == 200
        r = _withdraw(admin, row["id"], data="erased", confirm="P01")
        assert r.status_code == 200, r.text
        state = r.json()["participant"]["withdrawn"]
        assert state["data"] == "erased" and state["erased"]["session_databases"] == 2
        log = admin.get("/api/admin/study/WDR/withdrawals").json()["withdrawals"]
        assert [e["data"] for e in log] == ["kept", "erased"]

    def test_the_consent_record_and_the_cost_rows_stay(self, admin):
        admin.post("/api/admin/study/WDR/consent/form", json={"content": FORM})
        row = _enrol(admin)
        TestClient(app).post(
            f"/api/participant/{row['page_token']}/consent",
            json={"answers": {"a": True}, "typed_name": NAME},
        )
        _p, s = _session(row["sessions"][0]["token"])
        with get_registry().platform_lock:
            pdb.record_usage(
                _con(), actor_id=s["actor_id"], base_id=s["base_id"], model="m", category="ok",
                prompt_tokens=10, completion_tokens=5, cost_usd=0.01, attempts=1, latency_ms=1,
            )  # fmt: skip
        assert _withdraw(admin, row["id"], data="erased", confirm="P01").status_code == 200
        record = consent.standing(_con(), row["id"])
        assert record["status"] == "given" and record["typed_name"] == NAME
        assert _count("usage") == 1
        assert _count("sessions") == 1  # the tombstone: that a session was held, nothing in it
        assert _con().execute("SELECT base_id FROM sessions").fetchall() == [(None,)]

    def test_an_erasure_that_did_not_finish_says_so_and_can_be_run_again(self, admin, monkeypatch):
        row = _whole_participant(admin)
        real = withdrawal.erase_participant_rows

        def broken(*a, **k):
            raise RuntimeError("the disk is full")

        monkeypatch.setattr(withdrawal, "erase_participant_rows", broken)
        fragile = TestClient(app, raise_server_exceptions=False)
        fragile.cookies.update(admin.cookies)
        assert _withdraw(fragile, row["id"], data="erased", confirm="P01").status_code == 500
        state = _row(admin, row["id"])["withdrawn"]
        assert state["data"] == "erased" and state["complete"] is False
        todo = admin.get("/api/admin/study/WDR/participants").json()["todo"]
        assert todo[0]["urgent"] is True and "did not finish" in todo[0]["text"]
        assert todo[0]["participant_code"] == "P01"
        monkeypatch.setattr(withdrawal, "erase_participant_rows", real)
        r = _withdraw(admin, row["id"], data="erased", confirm="P01")
        assert r.status_code == 200, r.text
        done = r.json()["participant"]["withdrawn"]
        assert done["complete"] is True and done["id"] == state["id"]
        assert done["erased"]["texts"] == 2
        assert _count("withdrawals") == 1
        assert admin.get("/api/admin/study/WDR/participants").json()["todo"] == []

    def test_the_export_afterwards_has_the_flow_and_none_of_their_data(self, admin, tmp_path):
        gone = _whole_participant(admin)
        _whole_participant(admin, "Somebody Else")
        judge, judge_id = _as("judge", "Judge One")
        _judged(admin, judge, judge_id)
        _withdraw(admin, gone["id"], data="erased", confirm="P01")
        admin_id = _con().execute("SELECT id FROM actors WHERE kind = 'admin'").fetchone()[0]
        result = study_export.export_study("WDR", output_dir=str(tmp_path), exported_by=admin_id)
        assert result["sessions_failed"] == [] and len(result["sessions_exported"]) == 2
        with tarfile.open(result["archive"]) as tar:
            names = tar.getnames()

            def load(suffix):
                member = next(n for n in names if n.endswith(suffix))
                return json.load(io.TextIOWrapper(tar.extractfile(member), "utf-8"))

            people = {p["participant_code"]: p for p in load("/participants.json")}
            flow = load("/withdrawals.json")
            judging = load("text_judging.json")
            texts_in_archive = [n for n in names if n.endswith("/text.json")]
        assert len(texts_in_archive) == 2  # the other person's two; none of theirs
        # The panel's ratings of their texts are reported under their code.
        theirs = [t for t in judging["texts"] if t["participant_code"] == "P01"]
        assert len(theirs) == 2
        assert all(t["assignments"] and t["assignments"][0]["ratings"] for t in theirs)
        assert [p["participant_code"] for p in judging["pairs"]].count("P01") == 1
        assert people["P01"]["withdrawn"]["data"] == "erased"
        assert people["P01"]["first_condition"] == gone["first_condition"]
        assert people["P02"]["withdrawn"] is None
        (entry,) = flow
        assert (entry["subject"], entry["participant_code"], entry["data"]) == (
            "participant", "P01", "erased",
        )  # fmt: skip
        assert entry["recorded_by"].startswith("R-") and entry["erased"]["texts"] == 2
        assert "ratings" not in entry["erased"]
        assert "note" not in entry


# ─── Judges ──────────────────────────────────────────────────────────


class TestJudges:
    def _setup(self, admin):
        _whole_participant(admin)
        one, one_id = _as("judge", "Judge One")
        two, two_id = _as("judge", "Judge Two")
        (pair_one,) = _judged(admin, one, one_id)
        _judged(admin, two, two_id)
        return one, one_id, two, pair_one

    def _withdraw(self, client, judge_id, **body):
        return client.post(f"/api/admin/study/WDR/judges/{judge_id}/withdraw", json=body)

    def test_stopping_closes_their_queue_and_keeps_what_they_rated(self, admin):
        one, one_id, two, pair_one = self._setup(admin)
        before = {t: _count(t) for t in TABLES}
        staff, _ = _as("researcher")
        r = self._withdraw(staff, one_id, data="kept")
        assert r.status_code == 200, r.text
        assert {t: _count(t) for t in TABLES} == before
        assert one.get("/api/judge/pairs").json()["pairs"] == []
        r = one.get(f"/api/judge/pairs/{pair_one}")
        assert r.status_code == 409 and r.json()["detail"]["status"] == "withdrawn"
        r = admin.post("/api/admin/study/WDR/text-assignments", json={"judge_actor_id": one_id})
        assert r.status_code == 409 and r.json()["detail"]["status"] == "withdrawn"
        assert len(two.get("/api/judge/pairs").json()["pairs"]) == 1
        progress = {
            j["display_name"]: j for j in admin.get("/api/admin/study/WDR/texts").json()["judges"]
        }
        assert progress["Judge One"]["withdrawn"]["data"] == "kept"
        assert progress["Judge Two"]["withdrawn"] is None

    def test_erasing_removes_their_ratings_and_only_theirs(self, admin, tmp_path):
        one, one_id, two, _pair = self._setup(admin)
        staff, _ = _as("researcher")
        assert self._withdraw(staff, one_id, data="erased", confirm="Judge One").status_code == 403
        assert self._withdraw(admin, one_id, data="erased", confirm="judge one").status_code == 422
        r = self._withdraw(admin, one_id, data="erased", confirm="Judge One")
        assert r.status_code == 200, r.text
        (entry,) = r.json()["withdrawals"]
        assert (entry["subject"], entry["judge_name"], entry["data"]) == (
            "judge",
            "Judge One",
            "erased",
        )
        assert entry["erased"] == {
            "ratings": 2, "rankings": 1, "condition_guesses": 2, "pairs_assigned": 1,
            "checklists": 0, "stored_exports": 0,
        }  # fmt: skip
        for table in ("text_ratings", "text_condition_guesses", "text_assignments"):
            assert _count(table) == 2, table
        assert _count("text_pair_rankings") == 1 and _count("text_pair_assignments") == 1
        left = (
            _con().execute("SELECT DISTINCT judge_actor_id FROM text_pair_assignments").fetchall()
        )
        assert left != [(one_id,)] and len(left) == 1
        assert _count("study_texts") == 2  # the texts are the participant's, and stay
        assert self._withdraw(admin, one_id, data="erased", confirm="Judge One").status_code == 409
        admin_id = _con().execute("SELECT id FROM actors WHERE kind = 'admin'").fetchone()[0]
        result = study_export.export_study("WDR", output_dir=str(tmp_path), exported_by=admin_id)
        with tarfile.open(result["archive"]) as tar:
            member = next(n for n in tar.getnames() if n.endswith("/withdrawals.json"))
            (flow,) = json.load(io.TextIOWrapper(tar.extractfile(member), "utf-8"))
        assert flow["subject"] == "judge" and flow["judge_actor_id"].startswith("J-")

    def test_a_judge_who_is_not_one(self, admin):
        staff, staff_id = _as("researcher")
        assert self._withdraw(admin, staff_id, data="kept").status_code == 404
        assert self._withdraw(admin, 99999, data="kept").status_code == 404


# ─── The rules of the module ─────────────────────────────────────────


class TestTheRules:
    def test_the_log_is_never_deleted_and_updated_only_to_finish(self):
        import re

        import elenchus

        root = pathlib.Path(elenchus.__file__).parent
        for path in root.rglob("*.py"):
            text = path.read_text()
            assert not re.search(r"DELETE\s+FROM\s+withdrawals", text, re.I), path
            if path.name != "withdrawal.py":
                assert not re.search(r"UPDATE\s+withdrawals", text, re.I), path
        own = pathlib.Path(withdrawal.__file__).read_text()
        assert len(re.findall(r"UPDATE\s+withdrawals", own)) == 1

    def test_erasure_is_reached_only_through_the_withdrawal_routes(self):
        """`erase_*` and the study-record deletion behind it have two
        callers, both of which check for an administrator first."""
        src = pathlib.Path(srv.__file__).read_text()
        assert src.count("withdrawal.erase_participant_rows(") == 1
        assert src.count("withdrawal.erase_judge_rows(") == 1
        for route in ("def admin_withdraw_participant(", "def admin_withdraw_judge("):
            body = src[src.index(route) :][:4000]
            assert body.index("_withdrawal_checked(") < body.index("withdrawal.erase_")

    def test_the_promise_and_the_backups(self, admin, monkeypatch):
        report = admin.get("/api/admin/study/WDR/withdrawals").json()
        assert report["promised_days"] == 30 and report["backup_retention_days"] == 14
        assert report["backups_keep_the_promise"] is True
        monkeypatch.setenv("ELENCHUS_BACKUP_RETENTION_DAYS", "0")
        assert (
            admin.get("/api/admin/study/WDR/withdrawals").json()["backups_keep_the_promise"]
            is False
        )
        monkeypatch.setenv("ELENCHUS_BACKUP_RETENTION_DAYS", "45")
        assert (
            admin.get("/api/admin/study/WDR/withdrawals").json()["backups_keep_the_promise"]
            is False
        )
