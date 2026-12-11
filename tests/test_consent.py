"""The consent form a participant completes before a first session
(consent.py, platform migration 0032).

The approved procedure: "Before the first session the participant
completes an electronic consent form. No session takes place without it,
and the completed form is stored with its version and date." Two of its
statements are choices — open publication, interview quotations — that
decide what may be released, so the answers are stored as data.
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

from elenchus import auth, consent, study_export
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

CONFIG = {"topic_a_title": "A", "topic_b_title": "B", "min_gap_hours": 0, "task_minutes": 20}
# A name nobody else would type, so a leak shows.
SIGNED = "Ada Wilhelmina Lovelace-Byron"

FORM = {
    "version": "1.1",
    "date": "2026-12-09",
    "title": "Working with a language model: a comparison of two forms of interaction",
    "introduction": "Statements 1 to 3 are required to take part. Statements 4 to 6 are your choice.",
    "sections": [
        {
            "heading": "Required to take part",
            "statements": [
                {"key": "s1", "required": True, "text": "I have read the information letter."},
                {
                    "key": "s2",
                    "required": True,
                    "text": "I understand that taking part is voluntary.",
                },
                {"key": "s3", "required": True, "text": "I agree to take part in two sessions."},
            ],
        },
        {
            "heading": "Your choice: open publication",
            "text": "I agree that the material named in statement 4 may be published openly.",
            "statements": [
                {
                    "key": "s4",
                    "required": False,
                    "use": "open_publication",
                    "text": "My two finished texts and the transcripts of my exchanges.",
                },
                {
                    "key": "s5",
                    "required": False,
                    "use": "interview_quotations",
                    "text": "Short anonymised quotations from my interview may be used.",
                },
            ],
            "note": "I understand that openly published data cannot be recalled.",
        },
        {
            "heading": "Your choice: future contact",
            "statements": [
                {
                    "key": "s6",
                    "required": False,
                    "use": "future_contact",
                    "text": "You may contact me about follow-up studies.",
                }
            ],
        },
    ],
    "researcher_statement": "I have informed the participant about the study.",
    "contact": "Questions: the study team.",
}
ALL_YES = {"s1": True, "s2": True, "s3": True, "s4": True, "s5": True, "s6": True}
REQUIRED_ONLY = {"s1": True, "s2": True, "s3": True, "s4": False, "s5": False, "s6": False}


def _file(**changes) -> str:
    return json.dumps({**FORM, **changes})


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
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


def _study(
    staff: TestClient, study: str = "CON", *, form: bool = True, seed: bool = False
) -> None:
    assert staff.put(f"/api/admin/study/{study}/config", json=CONFIG).status_code == 200
    if seed:
        r = staff.post(
            f"/api/admin/study/{study}/allocation-seed", json={"seed": "a seed", "planned_n": 8}
        )
        assert r.status_code == 200, r.text
    if form:
        r = staff.post(f"/api/admin/study/{study}/consent/form", json={"content": _file()})
        assert r.status_code == 200, r.text


def _enrol(staff: TestClient, study: str = "CON", name: str = "Ada Lovelace") -> dict:
    r = staff.post(f"/api/admin/study/{study}/participants", json={"display_name": name})
    assert r.status_code == 200, r.text
    return r.json()


def _row(staff: TestClient, pid: int, study: str = "CON") -> dict:
    people = staff.get(f"/api/admin/study/{study}/participants").json()["participants"]
    return next(p for p in people if p["id"] == pid)


def _give(token: str, answers: dict = ALL_YES, name: str = SIGNED):
    return TestClient(app).post(
        f"/api/consent/{token}", json={"answers": answers, "typed_name": name}
    )


# ─── The form ────────────────────────────────────────────────────────


class TestTheForm:
    def test_uploading_it(self, caplog):
        staff, staff_id = _as("researcher", "Brad")
        _study(staff, form=False)
        info = staff.get("/api/admin/study/CON/consent").json()
        assert info["form"] is None and info["given"] == 0
        with caplog.at_level(logging.INFO, logger="elenchus.consent"):
            r = staff.post("/api/admin/study/CON/consent/form", json={"content": _file()})
        assert r.status_code == 200, r.text
        form = r.json()["form"]
        assert (form["version"], form["date"]) == ("1.1", "2026-12-09")
        assert (form["statements"], form["required"]) == (6, 3)
        assert form["uploaded_by"] == "Brad" and len(form["sha256"]) == 64
        assert "Consent form uploaded: study=CON" in caplog.text
        row = (
            _con()
            .execute("SELECT actor_id, subject, detail FROM audit_log WHERE action = 'upload'")
            .fetchone()
        )
        assert row[:2] == (staff_id, "consent form for CON")
        detail = json.loads(row[2])
        assert detail["kind"] == "consent_form" and detail["version"] == "1.1"
        assert detail["sha256"] == form["sha256"] and "voluntary" not in row[2]

    def test_the_same_form_again_is_refused_and_a_new_version_is_kept_beside_the_old(self):
        staff, _ = _as("researcher")
        _study(staff)
        r = staff.post("/api/admin/study/CON/consent/form", json={"content": _file()})
        assert r.status_code == 409 and r.json()["detail"]["status"] == "unchanged"
        r = staff.post("/api/admin/study/CON/consent/form", json={"content": _file(version="1.2")})
        assert r.status_code == 200
        assert r.json()["form"]["version"] == "1.2" and r.json()["form"]["earlier_forms"] == 1
        assert [f["version"] for f in consent.list_forms(_con(), "CON")] == ["1.1", "1.2"]

    def test_no_row_no_form(self, monkeypatch):
        from elenchus import audit_log

        staff, staff_id = _as("researcher")
        _study(staff, form=False)

        def boom(*a, **k):
            raise RuntimeError("the audit log is unavailable")

        monkeypatch.setattr(audit_log, "record", boom)
        with get_registry().platform_lock, pytest.raises(RuntimeError):
            consent.upload_form(_con(), study_id="CON", content=_file(), actor_id=staff_id)
        assert consent.current_form(_con(), "CON") is None

    @pytest.mark.parametrize(
        ("content", "says"),
        [
            ("", "empty"),
            ("not json", "not valid JSON"),
            ("{}", 'list of "sections"'),
            (_file(version=""), '"version"'),
            (_file(date="9 December 2026"), "YYYY-MM-DD"),
            (_file(title=""), '"title"'),
            (_file(sections=[{"heading": "x", "statements": []}]), "no statements"),
            (
                _file(
                    sections=[{"statements": [{"key": "Bad Key", "required": True, "text": "t"}]}]
                ),
                '"key"',
            ),
            (
                _file(
                    sections=[
                        {
                            "statements": [
                                {"key": "a", "required": True, "text": "t"},
                                {"key": "a", "required": True, "text": "u"},
                            ]
                        }
                    ]
                ),
                'Two statements have the key "a"',
            ),
            (_file(sections=[{"statements": [{"key": "a", "text": "t"}]}]), '"required"'),
            (
                _file(sections=[{"statements": [{"key": "a", "required": True, "text": ""}]}]),
                "text",
            ),
            (
                _file(sections=[{"statements": [{"key": "a", "required": False, "text": "t"}]}]),
                "at least one statement that is required",
            ),
            (
                _file(
                    sections=[
                        {
                            "statements": [
                                {
                                    "key": "a",
                                    "required": True,
                                    "use": "open_publication",
                                    "text": "t",
                                }
                            ]
                        }
                    ]
                ),
                "cannot be required",
            ),
            (
                _file(
                    sections=[
                        {
                            "statements": [
                                {"key": "a", "required": True, "text": "t"},
                                {"key": "b", "required": False, "use": "selling_it", "text": "t"},
                            ]
                        }
                    ]
                ),
                '"use" must be one of',
            ),
            (
                _file(
                    sections=[
                        {
                            "statements": [
                                {"key": "a", "required": True, "text": "t"},
                                {
                                    "key": "b",
                                    "required": False,
                                    "use": "future_contact",
                                    "text": "t",
                                },
                                {
                                    "key": "c",
                                    "required": False,
                                    "use": "future_contact",
                                    "text": "t",
                                },
                            ]
                        }
                    ]
                ),
                'Two statements have the use "future_contact"',
            ),
        ],
    )
    def test_a_file_that_is_not_a_consent_form(self, content, says):
        staff, _ = _as("researcher")
        _study(staff, form=False)
        r = staff.post("/api/admin/study/CON/consent/form", json={"content": content})
        assert r.status_code == 422, r.text
        assert says in r.json()["detail"]["user_message"]
        assert consent.current_form(_con(), "CON") is None

    def test_statements_are_numbered_in_the_order_they_appear(self):
        spec = consent.parse_form(_file())
        assert [(s["number"], s["key"]) for s in consent.statements(spec)] == [
            (1, "s1"),
            (2, "s2"),
            (3, "s3"),
            (4, "s4"),
            (5, "s5"),
            (6, "s6"),
        ]


# ─── The participant's page ──────────────────────────────────────────


class TestTheParticipantsPage:
    def test_a_participant_is_given_a_link_when_they_are_enrolled(self):
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        assert row["consent"]["required"] is True and row["consent"]["state"] == "requested"
        token = row["consent"]["token"]
        assert len(token) >= 40
        # The page needs no account and sets no session.
        anon = TestClient(app)
        r = anon.get(f"/api/consent/{token}")
        assert r.status_code == 200, r.text
        view = r.json()
        assert view["state"] == "open" and "set-cookie" not in r.headers
        assert view["form"]["version"] == "1.1" and view["form"]["title"] == FORM["title"]
        shown = [st for sec in view["form"]["sections"] for st in sec["statements"]]
        assert [st["number"] for st in shown] == [1, 2, 3, 4, 5, 6]
        assert view["form"]["sections"][1]["note"].startswith("I understand that openly")
        # Nothing about the person, and nothing that is the staff's.
        assert "Ada" not in r.text and "researcher_statement" not in r.text
        assert "P01" not in r.text

    def test_giving_consent(self, caplog):
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        token = row["consent"]["token"]
        with caplog.at_level(logging.INFO, logger="elenchus.consent"):
            r = _give(token, {**ALL_YES, "s5": False}, f"  {SIGNED}  ")
        assert r.status_code == 200, r.text
        view = r.json()
        assert view["state"] == "given" and view["typed_name"] == SIGNED
        assert view["answers"] == {**ALL_YES, "s5": False}
        assert view["given_at_utc"].endswith("Z") and view["researcher"] is None
        record = consent.standing(_con(), row["id"])
        assert record["status"] == "given" and record["form_version"] == "1.1"
        assert record["form_sha256"] == consent.current_form(_con(), "CON")["sha256"]
        # The journal says who by code and what was chosen — never the name typed.
        assert "Consent given: study=CON participant=P01 form_version=1.1" in caplog.text
        assert (
            "'open_publication': True" in caplog.text
            and "'interview_quotations': False" in caplog.text
        )
        assert SIGNED not in caplog.text and "Lovelace" not in caplog.text
        # The same link now shows what was agreed: the participant's copy.
        again = TestClient(app).get(f"/api/consent/{token}").json()
        assert again["state"] == "given" and again["typed_name"] == SIGNED

    def test_every_required_statement_must_be_ticked(self):
        staff, _ = _as("researcher")
        _study(staff)
        token = _enrol(staff)["consent"]["token"]
        r = _give(token, {**ALL_YES, "s2": False})
        assert r.status_code == 422
        message = r.json()["detail"]["user_message"]
        assert "Statements 1 to 3 are required to take part" in message
        assert consent.standing(_con(), 1) is None or not consent.is_given(
            _con(), consent.find_by_token(_con(), token)["participant_id"]
        )
        # The choices may all be left.
        assert _give(token, REQUIRED_ONLY).status_code == 200

    def test_it_needs_a_name_and_exactly_the_forms_statements(self):
        staff, _ = _as("researcher")
        _study(staff)
        token = _enrol(staff)["consent"]["token"]
        r = _give(token, ALL_YES, " ")
        assert r.status_code == 422 and "full name" in r.json()["detail"]["user_message"]
        assert _give(token, ALL_YES, "x" * 201).status_code == 422
        for bad in ({"s1": True}, {**ALL_YES, "extra": True}, {**ALL_YES, "s4": "yes"}, {}):
            assert _give(token, bad).status_code == 422, bad
        pid = consent.find_by_token(_con(), token)["participant_id"]
        assert not consent.is_given(_con(), pid)

    def test_a_form_is_completed_once(self):
        staff, _ = _as("researcher")
        _study(staff)
        token = _enrol(staff)["consent"]["token"]
        assert _give(token).status_code == 200
        r = _give(token, REQUIRED_ONLY, "Someone Else")
        assert r.status_code == 409 and r.json()["detail"]["status"] == "already_given"
        pid = consent.find_by_token(_con(), token)["participant_id"]
        assert consent.standing(_con(), pid)["typed_name"] == SIGNED

    def test_a_link_nobody_issued(self):
        anon = TestClient(app)
        assert anon.get("/api/consent/not-a-real-token").status_code == 404
        r = anon.post("/api/consent/not-a-real-token", json={"answers": {}, "typed_name": "x"})
        assert r.status_code == 404

    def test_the_form_shown_is_the_one_in_force_and_the_record_names_it(self):
        staff, _ = _as("researcher")
        _study(staff)
        token = _enrol(staff)["consent"]["token"]
        staff.post("/api/admin/study/CON/consent/form", json={"content": _file(version="1.2")})
        assert TestClient(app).get(f"/api/consent/{token}").json()["form"]["version"] == "1.2"
        assert _give(token).json()["form"]["version"] == "1.2"
        pid = consent.find_by_token(_con(), token)["participant_id"]
        assert consent.standing(_con(), pid)["form_version"] == "1.2"


# ─── No consent, no session ──────────────────────────────────────────


class TestNoConsentNoSession:
    def test_a_session_link_does_not_open_until_the_form_is_in(self, caplog):
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        first = row["sessions"][0]["token"]
        p = TestClient(app)
        with caplog.at_level(logging.INFO, logger="elenchus.server"):
            r = p.post(f"/api/study/{first}")
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["status"] == "consent_required" and "consent form" in detail["user_message"]
        assert "set-cookie" not in r.headers and "Session link held for consent" in caplog.text
        assert pdb.find_participant_token(_con(), first)["status"] == "scheduled"
        assert _give(row["consent"]["token"]).status_code == 200
        r = p.post(f"/api/study/{first}")
        assert r.status_code == 200 and r.json()["state"] == "briefing"

    def test_in_a_seeded_study_scheduling_waits_for_it_too(self):
        staff, _ = _as("researcher")
        _study(staff, seed=True)
        row = _enrol(staff)
        assert row["concealed"] is True and row["consent"]["state"] == "requested"
        r = staff.post(f"/api/admin/study/CON/participants/{row['id']}/schedule")
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert (
            detail["status"] == "consent_required"
            and "P01 has not completed" in detail["user_message"]
        )
        assert _row(staff, row["id"])["concealed"] is True
        assert _give(row["consent"]["token"]).status_code == 200
        r = staff.post(f"/api/admin/study/CON/participants/{row['id']}/schedule")
        assert r.status_code == 200 and r.json()["concealed"] is False
        assert len(r.json()["sessions"]) == 2

    def test_scheduling_can_make_the_researchers_statement_in_the_same_act(self):
        staff, staff_id = _as("researcher", "Steve Van Tuyl")
        _study(staff, seed=True)
        row = _enrol(staff)
        _give(row["consent"]["token"])
        r = staff.post(
            f"/api/admin/study/CON/participants/{row['id']}/schedule",
            json={"researcher_statement": True},
        )
        assert r.status_code == 200, r.text
        c = r.json()["consent"]
        assert c["researcher"]["name"] == "Steve Van Tuyl"
        assert consent.standing(_con(), row["id"])["researcher_by"] == staff_id
        # Without the flag, scheduling leaves the statement to be made.
        other = _enrol(staff, name="Grace Hopper")
        _give(other["consent"]["token"])
        r = staff.post(f"/api/admin/study/CON/participants/{other['id']}/schedule")
        assert r.status_code == 200 and r.json()["consent"]["researcher"] is None

    def test_a_study_without_a_form_is_not_gated(self):
        staff, _ = _as("researcher")
        _study(staff, form=False)
        row = _enrol(staff)
        assert row["consent"] == {"required": False, "state": "not_required"}
        assert TestClient(app).post(f"/api/study/{row['sessions'][0]['token']}").status_code == 200

    def test_a_hand_issued_test_link_is_not_gated(self):
        staff, _ = _as("researcher")
        _study(staff)
        r = staff.post(
            "/api/admin/study/tokens",
            json={"study_id": "CON", "condition": "baseline", "display_name": "Walk-in"},
        )
        assert TestClient(app).post(f"/api/study/{r.json()['token']}").status_code == 200

    def test_a_session_under_way_is_never_locked_out(self):
        """Resuming is not a first opening: asking again between the
        opening of a session and its end does not shut the participant out
        of it — it holds the *next* session."""
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        _give(row["consent"]["token"])
        first, second = (s["token"] for s in row["sessions"])
        p = TestClient(app)
        assert p.post(f"/api/study/{first}").status_code == 200
        r = staff.post(
            f"/api/admin/study/CON/participants/{row['id']}/consent/link",
            json={"reason": "The form changed to version 1.2."},
        )
        assert r.status_code == 200, r.text
        resumed = TestClient(app).post(f"/api/study/{first}")
        assert resumed.status_code == 200 and resumed.json()["resumed"] is True
        with get_registry().platform_lock:
            _con().execute("UPDATE sessions SET state = 'complete' WHERE study_token = ?", [first])
        held = TestClient(app).post(f"/api/study/{second}")
        assert held.status_code == 409 and held.json()["detail"]["status"] == "consent_required"

    def test_someone_enrolled_before_the_form_existed_is_held_until_asked_and_answered(self):
        staff, _ = _as("researcher")
        _study(staff, form=False)
        row = _enrol(staff)
        staff.post("/api/admin/study/CON/consent/form", json={"content": _file()})
        now = _row(staff, row["id"])
        assert now["consent"]["required"] is True and now["consent"]["state"] == "none"
        first = row["sessions"][0]["token"]
        assert TestClient(app).post(f"/api/study/{first}").status_code == 409
        r = staff.post(f"/api/admin/study/CON/participants/{row['id']}/consent/link", json={})
        assert r.status_code == 200 and r.json()["consent"]["state"] == "requested"
        _give(r.json()["consent"]["token"])
        assert TestClient(app).post(f"/api/study/{first}").status_code == 200


# ─── What the staff see and do ───────────────────────────────────────


class TestWhatTheStaffSeeAndDo:
    def test_the_roster_carries_the_state_and_the_choices(self):
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        _give(row["consent"]["token"], {**ALL_YES, "s5": False, "s6": False})
        c = _row(staff, row["id"])["consent"]
        assert c["state"] == "given" and c["form_version"] == "1.1" and c["outdated"] is False
        assert c["choices"] == {
            "open_publication": True,
            "interview_quotations": False,
            "future_contact": False,
        }
        assert c["given_at_utc"].endswith("Z") and "token" not in c
        assert c["researcher"] is None and c["researcher_statement_expected"] is True
        # The roster says that the form is in — not the name typed on it.
        assert SIGNED not in staff.get("/api/admin/study/CON/participants").text
        staff.post("/api/admin/study/CON/consent/form", json={"content": _file(version="1.2")})
        c = _row(staff, row["id"])["consent"]
        assert c["outdated"] is True and c["current_version"] == "1.2"

    def test_reading_the_completed_form(self):
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        url = f"/api/admin/study/CON/participants/{row['id']}/consent"
        assert staff.get(url).json()["state"] == "requested"
        _give(row["consent"]["token"], REQUIRED_ONLY)
        detail = staff.get(url).json()
        assert detail["participant_code"] == "P01" and detail["typed_name"] == SIGNED
        assert detail["form"] == {"version": "1.1", "date": "2026-12-09", "title": FORM["title"]}
        assert [(s["number"], s["required"], s["agreed"]) for s in detail["statements"]] == [
            (1, True, True),
            (2, True, True),
            (3, True, True),
            (4, False, False),
            (5, False, False),
            (6, False, False),
        ]
        assert detail["statements"][3]["use"] == "open_publication"
        assert detail["researcher_statement"] == FORM["researcher_statement"]
        assert detail["researcher"] is None and len(detail["asked"]) == 1

    def test_the_researchers_statement(self, caplog):
        staff, staff_id = _as("researcher", "Steve Van Tuyl")
        _study(staff)
        row = _enrol(staff)
        url = f"/api/admin/study/CON/participants/{row['id']}/consent/researcher-statement"
        r = staff.post(url)
        assert r.status_code == 409 and r.json()["detail"]["status"] == "not_given"
        _give(row["consent"]["token"])
        with caplog.at_level(logging.INFO, logger="elenchus.consent"):
            r = staff.post(url)
        assert r.status_code == 200, r.text
        made = r.json()["researcher"]
        assert made["name"] == "Steve Van Tuyl" and made["at_utc"].endswith("Z")
        assert "Researcher's statement made: study=CON participant=P01" in caplog.text
        assert consent.standing(_con(), row["id"])["researcher_by"] == staff_id
        assert _row(staff, row["id"])["consent"]["researcher"]["name"] == "Steve Van Tuyl"
        r = staff.post(url)
        assert r.status_code == 409 and r.json()["detail"]["status"] == "already_made"
        # The participant's copy now carries it.
        copy = TestClient(app).get(f"/api/consent/{row['consent']['token']}").json()
        assert copy["researcher"]["name"] == "Steve Van Tuyl"
        assert copy["researcher"]["statement"] == FORM["researcher_statement"]

    def test_asking_again_sets_the_consent_aside_and_keeps_it_on_record(self, caplog):
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        old = row["consent"]["token"]
        url = f"/api/admin/study/CON/participants/{row['id']}/consent/link"
        # Asked while a link is waiting: the same link.
        assert staff.post(url, json={}).json()["consent"]["token"] == old
        _give(old)
        r = staff.post(url, json={"reason": "why"})
        assert r.status_code == 422 and "say why" in r.json()["detail"]["user_message"]
        with caplog.at_level(logging.WARNING, logger="elenchus.consent"):
            r = staff.post(url, json={"reason": "They want to change statement 4."})
        assert r.status_code == 200, r.text
        c = r.json()["consent"]
        assert c["state"] == "requested" and c["token"] != old and c["earlier_consents"] == 1
        assert "ASKED AGAIN" in caplog.text
        assert consent.missing(_con(), "CON", row["id"]) is True
        # The old link says it has been replaced; the new one takes the answer.
        assert TestClient(app).get(f"/api/consent/{old}").json() == {"state": "replaced"}
        assert _give(old).status_code == 409
        assert _give(c["token"], {**ALL_YES, "s4": False}).status_code == 200
        asked = staff.get(f"/api/admin/study/CON/participants/{row['id']}/consent").json()["asked"]
        assert [a["status"] for a in asked] == ["given", "given"]
        assert asked[1]["reason"] == "They want to change statement 4."
        assert len(consent.history(_con(), row["id"])) == 2
        assert _row(staff, row["id"])["consent"]["choices"]["open_publication"] is False

    def test_the_session_sheet_shows_the_written_consent_beside_the_spoken_one(self):
        staff, _ = _as("researcher")
        _study(staff)
        row = _enrol(staff)
        _give(row["consent"]["token"])
        p = TestClient(app)
        p.post(f"/api/study/{row['sessions'][0]['token']}")
        sid = p.get("/api/study/session").json()["id"]
        line = staff.get(f"/api/admin/study/sessions/{sid}/log").json()["consent_form"]
        assert (
            line["required"] is True and line["state"] == "given" and line["form_version"] == "1.1"
        )
        assert "token" not in line

    def test_staff_only(self):
        staff, _ = _as("admin")
        _study(staff)
        row = _enrol(staff)
        _give(row["consent"]["token"])
        base = f"/api/admin/study/CON/participants/{row['id']}/consent"
        attempts = [
            ("get", "/api/admin/study/CON/consent", None),
            ("post", "/api/admin/study/CON/consent/form", {"content": _file(version="9")}),
            ("get", base, None),
            ("post", f"{base}/link", {"reason": "Because I should not be able to."}),
            ("post", f"{base}/researcher-statement", None),
        ]
        anon = TestClient(app)
        for method, url, body in attempts:
            r = getattr(anon, method)(url, **({"json": body} if body else {}))
            assert r.status_code == 401, (method, url)
        for kind in ("judge", "user"):
            c, _ = _as(kind)
            for method, url, body in attempts:
                r = getattr(c, method)(url, **({"json": body} if body else {}))
                assert r.status_code == 403 and SIGNED not in r.text, (kind, method, url)
        record = consent.standing(_con(), row["id"])
        assert record["status"] == "given" and record["researcher_at_utc"] is None
        assert consent.current_form(_con(), "CON")["version"] == "1.1"
        assert staff.get("/api/admin/study/NOPE/consent").status_code == 404
        assert staff.get("/api/admin/study/CON/participants/99999/consent").status_code == 404

    def test_a_participant_cannot_read_anyones_consent_through_the_staff_routes(self):
        staff, _ = _as("admin")
        _study(staff)
        row = _enrol(staff)
        _give(row["consent"]["token"])
        p = TestClient(app)
        assert p.post(f"/api/study/{row['sessions'][0]['token']}").status_code == 200
        r = p.get(f"/api/admin/study/CON/participants/{row['id']}/consent")
        assert r.status_code == 403 and SIGNED not in r.text
        for path in ("/api/study/session", "/api/study/session/clock"):
            assert SIGNED not in p.get(path).text


# ─── The export ──────────────────────────────────────────────────────


class TestTheExport:
    def test_the_choices_travel_under_the_code_and_the_record_stays(self, tmp_path):
        admin, admin_id = _as("admin")
        _study(admin)
        yes, no, pending = (
            _enrol(admin, name="A"),
            _enrol(admin, name="B"),
            _enrol(admin, name="C"),
        )
        _give(yes["consent"]["token"], ALL_YES)
        _give(no["consent"]["token"], REQUIRED_ONLY, "Somebody Quite Different")
        result = study_export.export_study("CON", output_dir=str(tmp_path), exported_by=admin_id)
        with tarfile.open(result["archive"]) as tar:
            names = tar.getnames()

            def load(suffix):
                member = next(n for n in names if n.endswith(suffix))
                return json.load(io.TextIOWrapper(tar.extractfile(member), "utf-8"))

            people = {p["participant_code"]: p["consent"] for p in load("/participants.json")}
            forms = load("/consent_forms.json")
            manifest = load("manifest.json")
            everything = "".join(
                tar.extractfile(m).read().decode("utf-8", "replace")
                for m in tar.getmembers()
                if m.isfile() and m.name.endswith(".json")
            )
        assert people["P01"]["given"] is True and people["P01"]["form_version"] == "1.1"
        assert people["P01"]["open_publication"] is True
        assert people["P01"]["interview_quotations"] is True
        assert people["P02"]["open_publication"] is False
        assert people["P02"]["interview_quotations"] is False
        assert people[pending["participant_code"]] == {"given": False}
        # Only the two choices that govern release leave; not future contact.
        assert "future_contact" not in people["P01"]
        (form,) = forms
        assert form["version"] == "1.1" and form["uploaded_by"].startswith("R-")
        assert (
            form["spec"]["sections"][0]["statements"][0]["text"]
            == "I have read the information letter."
        )
        # The record itself — the name typed, the link — is in no export,
        # not even beside the names.
        with open(result["pseudonym_file"]) as f:
            key = f.read()
        for leak in (SIGNED, "Somebody Quite Different", yes["consent"]["token"]):
            assert leak not in everything and leak not in key
        assert "UNMAPPED" not in everything
        assert manifest["versions"]["export_format"] == "10"


# ─── The module, on its own ──────────────────────────────────────────


class TestTheRecord:
    def test_nothing_in_the_package_deletes_a_consent(self):
        import pathlib
        import re

        import elenchus

        root = pathlib.Path(elenchus.__file__).parent
        for path in root.rglob("*.py"):
            text = path.read_text()
            assert not re.search(r"DELETE\s+FROM\s+consent_(records|forms)", text, re.I), path
            assert not re.search(r"UPDATE\s+consent_forms\b", text, re.I), path

    def test_the_gate(self):
        staff, _ = _as("researcher")
        _study(staff, form=False)
        row = _enrol(staff)
        con = _con()
        assert consent.missing(con, "CON", row["id"]) is False  # no form, no gate
        assert consent.missing(con, "CON", None) is False
        staff.post("/api/admin/study/CON/consent/form", json={"content": _file()})
        assert consent.missing(con, "CON", row["id"]) is True
        assert consent.missing(con, "CON", None) is False  # nobody behind the link
        assert consent.missing(con, "NO-SUCH-STUDY", row["id"]) is False

    def test_how_the_required_statements_are_named(self):
        def numbered(*numbers):
            return [{"number": n} for n in numbers]

        assert consent._numbers(numbered(1)) == "Statement 1 is"
        assert consent._numbers(numbered(1, 2, 3)) == "Statements 1 to 3 are"
        assert consent._numbers(numbered(1, 2, 5)) == "Statements 1, 2 and 5 are"
