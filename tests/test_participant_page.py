"""A participant's own page (participant_page.py, platform migration 0033).

The study's design constraint is that running it asks no more of the
session administrator than it must. One personal link per participant —
the consent form, then each session when it is open — replaces a link
for the form and one for each session, and the mail that follows when
one of them is opened too early.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tarfile

import pytest
from fastapi.testclient import TestClient

from elenchus import auth, consent, participant_page, study_export
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

# Topics nobody would type by accident, so a leak shows.
CONFIG = {
    "topic_a_title": "Zebrafish taxonomy",
    "topic_b_title": "Quasar catalogues",
    "min_gap_hours": 0,
    "task_minutes": 20,
}
NAME = "Ada Wilhelmina Lovelace-Byron"
FORM = json.dumps(
    {
        "version": "1.1",
        "date": "2026-12-09",
        "title": "A study",
        "sections": [
            {
                "statements": [
                    {"key": "s1", "required": True, "text": "I agree to take part."},
                    {
                        "key": "s2",
                        "required": False,
                        "use": "open_publication",
                        "text": "My texts may be published.",
                    },
                ]
            }
        ],
        "researcher_statement": "I have informed the participant.",
    }
)
YES = {"s1": True, "s2": False}


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "participant_pages",
            "consent_records",
            "consent_forms",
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


def _as(kind: str) -> tuple[TestClient, int]:
    actor_id = pdb.create_actor(
        _con(),
        kind=kind,
        email=f"{kind}-{os.urandom(3).hex()}@example.com",
        display_name=kind.title(),
        password_hash=auth.hash_password("pw"),
    )
    c = TestClient(app)
    c.cookies.set(auth.SESSION_COOKIE, auth.create_session(actor_id))
    return c, actor_id


def _study(staff: TestClient, *, form: bool = True, seed: bool = False, **config) -> None:
    r = staff.put("/api/admin/study/PAGE/config", json={**CONFIG, **config})
    assert r.status_code == 200, r.text
    if seed:
        r = staff.post("/api/admin/study/PAGE/allocation-seed", json={"seed": "s", "planned_n": 8})
        assert r.status_code == 200, r.text
    if form:
        r = staff.post("/api/admin/study/PAGE/consent/form", json={"content": FORM})
        assert r.status_code == 200, r.text


def _enrol(staff: TestClient, name: str = NAME) -> dict:
    r = staff.post("/api/admin/study/PAGE/participants", json={"display_name": name})
    assert r.status_code == 200, r.text
    return r.json()


def _page(token: str) -> dict:
    r = TestClient(app).get(f"/api/participant/{token}")
    assert r.status_code == 200, r.text
    return r.json()


def _consent(token: str, answers: dict = YES, name: str = NAME):
    return TestClient(app).post(
        f"/api/participant/{token}/consent", json={"answers": answers, "typed_name": name}
    )


def _states(token: str) -> list[str]:
    return [s["state"] for s in _page(token)["sessions"]]


def _run_session(start: str) -> TestClient:
    """Open a session by its own link and take it to the end."""
    p = TestClient(app)
    assert p.post(f"/api/study/{start}").status_code == 200
    p.post("/api/study/session/begin-tutorial")
    p.post("/api/study/session/begin-task")
    p.put("/api/study/session/text", json={"content": "x", "trigger": "autosave"})
    assert p.post("/api/study/session/finish", json={"content": "Done."}).status_code == 200
    for state in ("surveyed", "complete"):
        r = p.post("/api/study/session/advance", json={"to_state": state})
        assert r.status_code == 200
    # The last screen — "All done" — is drawn from this answer.
    assert r.json()["state"] == "complete"
    return p


class TestTheLink:
    def test_enrolment_makes_it_and_the_roster_carries_it(self, caplog):
        staff, staff_id = _as("researcher")
        _study(staff)
        with caplog.at_level(logging.INFO, logger="elenchus.participant_page"):
            row = _enrol(staff)
        token = row["page_token"]
        assert token and len(token) >= 40
        assert "Participant page made: study=PAGE participant=P01" in caplog.text
        assert NAME not in caplog.text and token not in caplog.text
        (listed,) = staff.get("/api/admin/study/PAGE/participants").json()["participants"]
        assert listed["page_token"] == token
        stored = _con().execute("SELECT created_by FROM participant_pages").fetchall()
        assert stored == [(staff_id,)]

    def test_a_concealed_row_carries_it_too(self):
        """With a seed the link is the first thing sent — before the
        sequence is revealed, since consent comes before scheduling."""
        staff, _ = _as("researcher")
        _study(staff, seed=True)
        row = _enrol(staff)
        assert row["concealed"] is True and row["page_token"]
        assert _states(row["page_token"]) == ["not_scheduled", "not_scheduled"]

    def test_someone_enrolled_before_pages_can_be_given_one_and_it_never_moves(self):
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        with get_registry().platform_lock:
            _con().execute("DELETE FROM participant_pages")  # as before migration 0033
        (listed,) = staff.get("/api/admin/study/PAGE/participants").json()["participants"]
        assert listed["page_token"] is None
        url = f"/api/admin/study/PAGE/participants/{row['id']}/page"
        made = staff.post(url).json()["page_token"]
        assert made and made != row["page_token"]
        assert staff.post(url).json()["page_token"] == made  # asked again: the same address
        assert _page(made)["sessions"][0]["period"] == 1

    def test_only_staff_make_one(self):
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        url = f"/api/admin/study/PAGE/participants/{row['id']}/page"
        for kind in ("user", "judge"):
            other, _ = _as(kind)
            assert other.post(url).status_code == 403, kind
        assert TestClient(app).post(url).status_code == 401
        admin, _ = _as("admin")
        assert admin.post(url).status_code == 200
        assert staff.post("/api/admin/study/PAGE/participants/99999/page").status_code == 404

    def test_a_link_that_is_nobodys(self):
        assert TestClient(app).get("/api/participant/not-a-token").status_code == 404
        r = _consent("not-a-token")
        assert r.status_code == 404


class TestConsentOnThePage:
    def test_the_form_then_the_copy(self, caplog):
        staff, _ = _as("researcher")
        _study(staff)
        token = _enrol(staff)["page_token"]
        view = _page(token)
        assert view["consent"]["state"] == "open"
        assert view["consent"]["form"]["version"] == "1.1"
        assert _states(token) == ["needs_consent", "needs_consent"]
        assert all("start" not in s for s in view["sessions"])
        with caplog.at_level(logging.INFO, logger="elenchus.consent"):
            r = _consent(token)
        assert r.status_code == 200, r.text
        after = r.json()
        assert after["consent"]["state"] == "given"
        assert after["consent"]["typed_name"] == NAME  # their copy: what they typed here
        assert after["consent"]["answers"] == YES
        assert after["sessions"][0]["state"] == "ready"
        assert NAME not in caplog.text
        (row,) = staff.get("/api/admin/study/PAGE/participants").json()["participants"]
        assert row["consent"]["state"] == "given"
        assert row["consent"]["choices"]["open_publication"] is False

    def test_what_the_form_requires_is_required_here_too(self):
        staff, _ = _as("researcher")
        _study(staff)
        token = _enrol(staff)["page_token"]
        r = _consent(token, {"s1": False, "s2": True})
        assert r.status_code == 422 and "user_message" in r.json()["detail"]
        assert _consent(token, YES, " ").status_code == 422
        assert _page(token)["consent"]["state"] == "open"
        assert _consent(token).status_code == 200
        again = _consent(token)
        assert again.status_code == 409 and again.json()["detail"]["status"] == "already_given"

    def test_a_form_uploaded_after_enrolment_is_on_the_page_without_anyone_asking(self):
        """Nobody has to make a consent link for someone enrolled before
        the form was there: the page shows the form whenever consent is
        missing, and stores what is given."""
        staff, _ = _as("researcher")
        _study(staff, form=False)
        row = _enrol(staff)
        token = row["page_token"]
        assert _page(token)["consent"] == {"state": "not_required"}
        assert _states(token) == ["ready", "waiting"]
        staff.post("/api/admin/study/PAGE/consent/form", json={"content": FORM})
        assert consent.standing(_con(), row["id"]) is None
        assert _page(token)["consent"]["state"] == "open"
        assert _states(token) == ["needs_consent", "needs_consent"]
        assert _consent(token).status_code == 200
        record = consent.standing(_con(), row["id"])
        assert record["status"] == "given" and record["form_version"] == "1.1"
        assert _states(token)[0] == "ready"

    def test_asked_again_the_same_link_shows_the_form_again(self):
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        token = row["page_token"]
        _consent(token)
        r = staff.post(
            f"/api/admin/study/PAGE/participants/{row['id']}/consent/link",
            json={"reason": "They asked to change an answer."},
        )
        assert r.status_code == 200, r.text
        assert r.json()["page_token"] == token  # nothing new to send
        assert _page(token)["consent"]["state"] == "open"
        assert _states(token)[0] == "needs_consent"
        assert _consent(token, {"s1": True, "s2": True}).status_code == 200
        (listed,) = staff.get("/api/admin/study/PAGE/participants").json()["participants"]
        assert listed["consent"]["choices"]["open_publication"] is True
        assert listed["consent"]["earlier_consents"] == 1

    def test_the_consent_link_and_the_page_agree(self):
        """A consent link sent before pages existed still works, and the
        page shows what was given through it."""
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        r = TestClient(app).post(
            f"/api/consent/{row['consent']['token']}", json={"answers": YES, "typed_name": NAME}
        )
        assert r.status_code == 200
        assert _page(row["page_token"])["consent"]["state"] == "given"


class TestSessionsOnThePage:
    def test_start_continue_done_and_then_the_second(self):
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        token = row["page_token"]
        _consent(token)
        first, second = _page(token)["sessions"]
        assert (first["state"], first["start"]) == ("ready", row["sessions"][0]["token"])
        assert second == {"period": 2, "state": "waiting", "reason": "first_not_started",
                          "opens_at": None}  # fmt: skip
        p = TestClient(app)
        assert p.post(f"/api/study/{first['start']}").status_code == 200
        first, second = _page(token)["sessions"]
        assert first["state"] == "in_progress" and first["start"] == row["sessions"][0]["token"]
        assert second["state"] == "waiting" and second["reason"] == "first_still_open"
        assert _page(token)["all_done"] is False
        # The session's own page knows the way back.
        assert p.get("/api/study/session").json()["participant_page_token"] == token
        done = _run_session(first["start"])
        # …and the last screen too, which is drawn from the final answer.
        assert done.get("/api/study/session").status_code == 404
        first, second = _page(token)["sessions"]
        assert first == {"period": 1, "state": "done"}
        assert (second["state"], second["start"]) == ("ready", row["sessions"][1]["token"])
        _run_session(second["start"])
        view = _page(token)
        assert [s["state"] for s in view["sessions"]] == ["done", "done"]
        assert view["all_done"] is True

    def test_the_gap_between_sessions_is_said_with_its_time(self):
        staff, _ = _as("researcher")
        _study(staff, min_gap_hours=48)
        row = _enrol(staff)
        token = row["page_token"]
        _consent(token)
        _run_session(_page(token)["sessions"][0]["start"])
        second = _page(token)["sessions"][1]
        assert second["state"] == "waiting" and second["reason"] == "too_soon"
        assert second["opens_at"] and "start" not in second

    def test_with_a_seed_a_session_opens_once_it_is_scheduled(self):
        staff, _ = _as("researcher")
        _study(staff, seed=True)
        row = _enrol(staff)
        token = row["page_token"]
        _consent(token)
        assert _states(token) == ["not_scheduled", "not_scheduled"]
        r = staff.post(f"/api/admin/study/PAGE/participants/{row['id']}/schedule")
        assert r.status_code == 200, r.text
        assert _states(token) == ["ready", "waiting"]

    def test_an_interrupted_session_is_over_and_a_voided_one_unavailable(self):
        staff, _ = _as("researcher")
        _study(staff, form=False)
        row = _enrol(staff)
        token = row["page_token"]
        p = TestClient(app)
        opened = p.post(f"/api/study/{row['sessions'][0]['token']}").json()
        staff.post(f"/api/admin/study/sessions/{opened['session_id']}/interrupt")
        assert _states(token)[0] == "done"
        with get_registry().platform_lock:
            pdb.void_participant_token(_con(), row["sessions"][1]["token"])
        assert _page(token)["sessions"][1] == {"period": 2, "state": "unavailable"}

    def test_a_hand_issued_link_has_no_page(self):
        staff, _ = _as("researcher")
        _study(staff, form=False)
        r = staff.post(
            "/api/admin/study/tokens",
            json={"study_id": "PAGE", "condition": "baseline", "display_name": "Walk-in"},
        )
        p = TestClient(app)
        assert p.post(f"/api/study/{r.json()['token']}").status_code == 200
        assert p.get("/api/study/session").json()["participant_page_token"] is None


class TestWhatThePageNeverSays:
    def test_not_the_name_the_code_the_topic_or_the_condition(self):
        """A participant must not learn a session's topic or condition
        before it, and the page is reachable by anyone holding the link —
        so it carries nothing about the person that they did not type."""
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff, name="Enrolled Under-This-Name")
        token = row["page_token"]

        def check():
            text = json.dumps(_page(token))
            for secret in (
                "Enrolled Under-This-Name",
                row["participant_code"],
                "Zebrafish",
                "Quasar",
                "elenchus",
                "baseline",
                "first_condition",
                "first_topic",
            ):
                assert secret not in text, secret

        check()
        _consent(token)
        check()
        _run_session(_page(token)["sessions"][0]["start"])
        check()

    def test_it_sets_no_session_and_needs_none(self):
        staff, _ = _as("researcher")
        _study(staff)
        token = _enrol(staff)["page_token"]
        anon = TestClient(app)
        r = anon.get(f"/api/participant/{token}")
        assert r.status_code == 200 and auth.SESSION_COOKIE not in r.cookies
        r = anon.post(
            f"/api/participant/{token}/consent", json={"answers": YES, "typed_name": NAME}
        )
        assert r.status_code == 200 and auth.SESSION_COOKIE not in r.cookies
        assert anon.get("/api/auth/me").status_code == 401
        before = _con().execute("SELECT count(*) FROM auth_sessions").fetchone()[0]
        _page(token)
        assert _con().execute("SELECT count(*) FROM auth_sessions").fetchone()[0] == before

    def test_the_link_is_in_no_export(self, tmp_path):
        admin, admin_id = _as("admin")
        _study(admin)
        row = _enrol(admin)
        _consent(row["page_token"])
        result = study_export.export_study("PAGE", output_dir=str(tmp_path), exported_by=admin_id)
        with tarfile.open(result["archive"]) as tar:
            everything = b"".join(
                tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()
            )
        assert row["page_token"].encode() not in everything
        assert b"participant_pages" not in everything


class TestTheModule:
    def test_ensure_is_idempotent_and_view_reads_only(self):
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        con = _con()
        participant = pdb.find_study_participant(con, row["id"])
        assert (
            participant_page.ensure(con, participant=participant, actor_id=None)
            == (row["page_token"])
        )
        counts = lambda: [  # noqa: E731
            con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("participant_pages", "consent_records", "audit_log", "sessions")
        ]
        before = counts()
        participant_page.view(con, row["page_token"])
        assert counts() == before
        with pytest.raises(LookupError):
            participant_page.view(con, "")

    def test_nothing_in_the_package_removes_a_page(self):
        import pathlib

        src = pathlib.Path(participant_page.__file__).read_text()
        assert "DELETE" not in src and "UPDATE" not in src
