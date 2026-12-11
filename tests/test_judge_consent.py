"""The consent form an expert judge completes before rating
(judge_consent.py, platform migration 0034).

Judges have their own information letter and consent form. The form is
the study's, uploaded like the participants'; the judge completes it in
the application, signed in, before the first pair opens — so nobody has
to send a link or check a box: no consent, no rating.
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

from elenchus import auth, consent, judge_consent, study_export
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

CONFIG = {"topic_a_title": "Tides", "topic_b_title": "Clouds", "min_gap_hours": 0}
GOOD = {"coverage": 5, "correctness": 6, "concision": 4, "reasoning": 5}
WHY = {d: "A sentence about it." for d in GOOD}
# A name nobody else would type, so a leak shows.
SIGNED = "Hypatia Theonsdottir-Alexandrina"

JUDGE_FORM = {
    "audience": "judge",
    "version": "1.0",
    "date": "2026-12-09",
    "title": "Consent form for expert judges",
    "sections": [
        {
            "heading": "Required to take part",
            "statements": [
                {"key": "j1", "required": True, "text": "I have read the letter for judges."},
                {"key": "j2", "required": True, "text": "I will rate the texts independently."},
            ],
        },
        {
            "heading": "Your choice",
            "statements": [
                {
                    "key": "j3",
                    "required": False,
                    "use": "named_acknowledgement",
                    "text": "I agree to be thanked by name.",
                }
            ],
        },
    ],
}
YES = {"j1": True, "j2": True, "j3": True}
PARTICIPANT_FORM = {
    "version": "1.1",
    "date": "2026-12-09",
    "title": "The participants' form",
    "sections": [
        {"statements": [{"key": "s1", "required": True, "text": "I agree to take part."}]}
    ],
}


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "judge_consent_records",
            "consent_records",
            "consent_forms",
            "participant_pages",
            "text_condition_guesses",
            "text_pair_rankings",
            "text_pair_assignments",
            "text_ratings",
            "text_assignments",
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


def _upload(staff: TestClient, form: dict, study: str = "JUD"):
    return staff.post(f"/api/admin/study/{study}/consent/form", json={"content": json.dumps(form)})


def _study(staff: TestClient, study: str = "JUD", *, people: int = 1, form: bool = True) -> None:
    """A study whose `people` participants have each written both texts."""
    assert staff.put(f"/api/admin/study/{study}/config", json=CONFIG).status_code == 200
    for i in range(people):
        person = staff.post(
            f"/api/admin/study/{study}/participants", json={"display_name": f"Person {i}"}
        ).json()
        for planned in person["sessions"]:
            p = TestClient(app)
            assert p.post(f"/api/study/{planned['token']}").status_code == 200
            p.post("/api/study/session/begin-tutorial")
            p.post("/api/study/session/begin-task")
            r = p.post(
                "/api/study/session/finish",
                json={"content": f"A text on {planned['topic_title']}."},
            )
            assert r.status_code == 200
            for state in ("surveyed", "complete"):
                p.post("/api/study/session/advance", json={"to_state": state})
    if form:
        assert _upload(staff, JUDGE_FORM, study).status_code == 200


def _assign(staff: TestClient, judge_id: int, study: str = "JUD") -> None:
    r = staff.post(f"/api/admin/study/{study}/text-assignments", json={"judge_actor_id": judge_id})
    assert r.status_code == 200 and r.json()["created"] >= 1, r.text


def _give(judge: TestClient, answers: dict = YES, name: str = SIGNED):
    form_id = judge.get("/api/judge/consent").json()["outstanding"][0]["form_id"]
    return judge.post(
        f"/api/judge/consent/{form_id}", json={"answers": answers, "typed_name": name}
    )


def _pair_ids(study: str = "JUD") -> list[int]:
    return [p["id"] for p in pdb.list_text_pairs_for_study(_con(), study)]


# ─── The form ────────────────────────────────────────────────────────


class TestTheJudgesForm:
    def test_it_is_uploaded_with_the_same_control_and_kept_apart(self, caplog):
        staff, staff_id = _as("researcher", "Brad")
        assert staff.put("/api/admin/study/JUD/config", json=CONFIG).status_code == 200
        assert staff.get("/api/admin/study/JUD/consent").json()["judge_form"] is None
        with caplog.at_level(logging.INFO, logger="elenchus.consent"):
            info = _upload(staff, JUDGE_FORM).json()
        assert "audience=judge" in caplog.text
        # The study still has no form for participants: sessions are not gated.
        assert info["form"] is None
        jf = info["judge_form"]
        assert (jf["version"], jf["statements"], jf["required"]) == ("1.0", 3, 2)
        assert jf["uploaded_by"] == "Brad" and (jf["judges"], jf["given"]) == (0, 0)
        assert consent.required(_con(), "JUD") is False
        assert judge_consent.required(_con(), "JUD") is True
        # And the other way round.
        info = _upload(staff, PARTICIPANT_FORM).json()
        assert info["form"]["version"] == "1.1" and info["form"]["earlier_forms"] == 0
        assert info["judge_form"]["version"] == "1.0"
        (row,) = [r for r in staff_audit() if json.loads(r[1]).get("audience") == "judge"]
        assert row[0] == "judges' consent form for JUD"
        # The same judges' form again is refused; a changed one replaces it.
        again = _upload(staff, JUDGE_FORM)
        assert (
            again.status_code == 409
            and "judges' consent form" in again.json()["detail"]["user_message"]
        )
        assert _upload(staff, {**JUDGE_FORM, "version": "1.1"}).status_code == 200
        assert consent.current_form(_con(), "JUD")["version"] == "1.1"  # the participants'
        assert judge_consent.current_form(_con(), "JUD")["version"] == "1.1"  # the judges'

    def test_each_audience_has_its_own_uses(self):
        staff, _ = _as("researcher")
        assert staff.put("/api/admin/study/JUD/config", json=CONFIG).status_code == 200
        wrong = json.loads(json.dumps(JUDGE_FORM))
        wrong["sections"][1]["statements"][0]["use"] = "open_publication"
        r = _upload(staff, wrong)
        assert (
            r.status_code == 422 and "named_acknowledgement" in r.json()["detail"]["user_message"]
        )
        mixed = json.loads(json.dumps(PARTICIPANT_FORM))
        mixed["sections"][0]["statements"].append(
            {"key": "s2", "required": False, "use": "named_acknowledgement", "text": "Thank me."}
        )
        assert _upload(staff, mixed).status_code == 422
        r = _upload(staff, {**JUDGE_FORM, "audience": "everyone"})
        assert r.status_code == 422 and "audience" in r.json()["detail"]["user_message"]

    def test_the_documented_practice_form_is_a_valid_one(self):
        path = pathlib.Path(__file__).parent.parent / "docs" / "judge-consent-form-example.json"
        spec = consent.parse_form(path.read_text(encoding="utf-8"))
        assert spec["audience"] == "judge" and "practice" in spec["title"].lower()
        statements = consent.statements(spec)
        assert [st["use"] for st in statements if st["use"]] == ["named_acknowledgement"]
        assert sum(st["required"] for st in statements) == 3


def staff_audit():
    return (
        _con()
        .execute("SELECT subject, detail FROM audit_log WHERE action = 'upload' ORDER BY id")
        .fetchall()
    )


# ─── No consent, no rating ───────────────────────────────────────────


class TestNoConsentNoRating:
    def test_the_queue_asks_first_and_opens_when_the_form_is_in(self, caplog):
        staff, _ = _as("researcher")
        _study(staff)
        judge, judge_id = _as("judge", "Judge One")
        _assign(staff, judge_id)
        (pair_id,) = _pair_ids()
        queue = judge.get("/api/judge/pairs").json()
        assert queue["pairs"] == [] and queue["consent_outstanding"] == 1
        assert queue["guessing"]["open"] is False
        overview = judge.get("/api/judge/consent").json()
        (form,) = overview["outstanding"]
        assert overview["given"] == [] and form["form"]["version"] == "1.0"
        # Every way into the pair is shut, and says why.
        for r in (
            judge.get(f"/api/judge/pairs/{pair_id}"),
            judge.post(
                f"/api/judge/pairs/{pair_id}/rate",
                json={"label": "A", "ratings": GOOD, "justifications": WHY},
            ),
            judge.post(f"/api/judge/pairs/{pair_id}/rank", json={"preferred": "A"}),
            judge.post(
                "/api/judge/guesses",
                json={"pair_id": pair_id, "label": "A", "guess": "unsure", "confidence": 1},
            ),
        ):
            assert r.status_code == 409, r.text
            assert r.json()["detail"]["status"] == "consent_required"
        assert judge.get("/api/judge/guesses").json()["items"] == []
        with caplog.at_level(logging.INFO, logger="elenchus.judge_consent"):
            r = _give(judge)
        assert r.status_code == 200, r.text
        assert SIGNED not in caplog.text
        assert "Judge consent given: study=JUD" in caplog.text
        assert "'named_acknowledgement': True" in caplog.text
        after = r.json()
        assert after["outstanding"] == [] and after["given"][0]["typed_name"] == SIGNED
        queue = judge.get("/api/judge/pairs").json()
        assert [p["pair_id"] for p in queue["pairs"]] == [pair_id]
        assert queue["consent_outstanding"] == 0
        assert judge.get(f"/api/judge/pairs/{pair_id}").status_code == 200

    def test_what_the_form_requires(self):
        staff, _ = _as("researcher")
        _study(staff)
        judge, judge_id = _as("judge")
        _assign(staff, judge_id)
        r = _give(judge, {"j1": True, "j2": False, "j3": True})
        assert r.status_code == 422 and "user_message" in r.json()["detail"]
        assert _give(judge, YES, "").status_code == 422
        assert _give(judge, {"j1": True}).status_code == 422
        form_id = judge.get("/api/judge/consent").json()["outstanding"][0]["form_id"]
        assert _give(judge, {**YES, "j3": False}).status_code == 200
        again = judge.post(
            f"/api/judge/consent/{form_id}", json={"answers": YES, "typed_name": SIGNED}
        )
        assert again.status_code == 409 and again.json()["detail"]["status"] == "already_given"
        record = judge_consent.standing(_con(), "JUD", judge_id)
        assert record["answers"] == {"j1": True, "j2": True, "j3": False}

    def test_a_study_without_a_judges_form_is_not_gated(self):
        staff, _ = _as("researcher")
        _study(staff, form=False)
        _upload(staff, PARTICIPANT_FORM)  # the participants' form gates no judge
        judge, judge_id = _as("judge")
        _assign(staff, judge_id)
        queue = judge.get("/api/judge/pairs").json()
        assert len(queue["pairs"]) == 1 and queue["consent_outstanding"] == 0
        assert judge.get("/api/judge/consent").json() == {"outstanding": [], "given": []}

    def test_it_is_each_judges_own_and_only_for_a_study_they_have_work_in(self):
        staff, _ = _as("researcher")
        _study(staff)
        one, one_id = _as("judge", "One")
        two, two_id = _as("judge", "Two")
        _assign(staff, one_id)
        form_id = one.get("/api/judge/consent").json()["outstanding"][0]["form_id"]
        # A judge with no work in the study has nothing to complete — and can't.
        assert two.get("/api/judge/consent").json()["outstanding"] == []
        r = two.post(f"/api/judge/consent/{form_id}", json={"answers": YES, "typed_name": "Two"})
        assert r.status_code == 404
        _assign(staff, two_id)
        assert _give(one).status_code == 200
        assert judge_consent.missing(_con(), "JUD", two_id) is True
        assert two.get("/api/judge/pairs").json()["pairs"] == []
        # The participants' form is nobody's to complete this way.
        _upload(staff, PARTICIPANT_FORM)
        participants_form = consent.current_form(_con(), "JUD")["id"]
        r = two.post(
            f"/api/judge/consent/{participants_form}",
            json={"answers": {"s1": True}, "typed_name": "Two"},
        )
        assert r.status_code == 404
        # Nor is any of it anyone else's business.
        for kind in ("user", "researcher"):
            other, _ = _as(kind)
            assert other.get("/api/judge/consent").status_code == 403, kind
        assert TestClient(app).get("/api/judge/consent").status_code == 401

    def test_work_in_another_study_is_not_held(self):
        staff, _ = _as("researcher")
        _study(staff, "OPEN", form=False)
        _study(staff, "JUD")
        judge, judge_id = _as("judge")
        _assign(staff, judge_id, "OPEN")
        _assign(staff, judge_id, "JUD")
        (open_pair,) = _pair_ids("OPEN")
        queue = judge.get("/api/judge/pairs").json()
        assert [p["pair_id"] for p in queue["pairs"]] == [open_pair]
        assert queue["consent_outstanding"] == 1
        assert judge.get(f"/api/judge/pairs/{open_pair}").status_code == 200

    def test_a_replaced_form_is_the_one_shown_and_an_old_one_is_refused(self):
        staff, _ = _as("researcher")
        _study(staff)
        judge, judge_id = _as("judge")
        _assign(staff, judge_id)
        old = judge.get("/api/judge/consent").json()["outstanding"][0]["form_id"]
        assert _upload(staff, {**JUDGE_FORM, "version": "1.1"}).status_code == 200
        r = judge.post(f"/api/judge/consent/{old}", json={"answers": YES, "typed_name": SIGNED})
        assert r.status_code == 409 and r.json()["detail"]["status"] == "replaced"
        assert _give(judge).status_code == 200
        assert judge_consent.standing(_con(), "JUD", judge_id)["form_version"] == "1.1"


# ─── The staff's side ────────────────────────────────────────────────


class TestTheStaffsSide:
    def test_panel_progress_the_form_and_the_to_do_list(self):
        staff, _ = _as("researcher")
        _study(staff)
        judge, judge_id = _as("judge", "Judge One")
        _assign(staff, judge_id)

        def progress():
            (row,) = staff.get("/api/admin/study/JUD/texts").json()["judges"]
            return row["consent"]

        def todo():
            return [
                t
                for t in staff.get("/api/admin/study/JUD/participants").json()["todo"]
                if t["who"] == "judge"
            ]

        assert progress() == {
            "required": True, "state": "missing", "asked_again": False, "current_version": "1.0",
        }  # fmt: skip
        (item,) = todo()
        assert "Judge One has not completed the judges' consent form" in item["text"]
        assert item["urgent"] is False
        assert staff.get("/api/admin/study/JUD/consent").json()["judge_form"]["given"] == 0
        _give(judge)
        state = progress()
        assert state["state"] == "given" and state["form_version"] == "1.0"
        assert state["choices"] == {"named_acknowledgement": True} and state["outdated"] is False
        assert todo() == []
        jf = staff.get("/api/admin/study/JUD/consent").json()["judge_form"]
        assert (jf["judges"], jf["given"]) == (1, 1)
        detail = staff.get(f"/api/admin/study/JUD/judges/{judge_id}/consent").json()
        assert detail["typed_name"] == SIGNED and detail["judge_name"] == "Judge One"
        assert [s["agreed"] for s in detail["statements"]] == [True, True, True]
        assert detail["statements"][2]["use"] == "named_acknowledgement"
        # A new version of the form leaves a consent given standing, and says so.
        _upload(staff, {**JUDGE_FORM, "version": "2.0"})
        assert progress()["outdated"] is True and progress()["current_version"] == "2.0"
        assert len(judge.get("/api/judge/pairs").json()["pairs"]) == 1

    def test_asking_again_shuts_the_queue_and_keeps_what_was_given(self, caplog):
        staff, staff_id = _as("researcher", "Steve")
        _study(staff)
        judge, judge_id = _as("judge")
        _assign(staff, judge_id)
        _give(judge)
        url = f"/api/admin/study/JUD/judges/{judge_id}/consent/ask-again"
        assert staff.post(url, json={"reason": "no"}).status_code == 422
        with caplog.at_level(logging.WARNING, logger="elenchus.judge_consent"):
            r = staff.post(url, json={"reason": "They asked to change statement 3."})
        assert r.status_code == 200, r.text
        assert "ASKED AGAIN" in caplog.text and SIGNED not in caplog.text
        detail = r.json()
        assert detail["state"] == "missing" and detail["asked_again"] is True
        (earlier,) = detail["history"]
        assert earlier["set_aside_by"] == "Steve"
        assert earlier["set_aside_reason"] == "They asked to change statement 3."
        assert judge.get("/api/judge/pairs").json()["pairs"] == []
        assert staff.post(url, json={"reason": "And once more, please."}).status_code == 409
        assert _give(judge, {**YES, "j3": False}).status_code == 200
        rows = judge_consent.history(_con(), "JUD", judge_id)
        assert [r["answers"]["j3"] for r in rows] == [True, False]
        assert rows[0]["set_aside_by"] == staff_id and rows[1]["set_aside_at_utc"] is None
        assert len(judge.get("/api/judge/pairs").json()["pairs"]) == 1

    def test_only_staff_read_a_judges_form(self):
        staff, _ = _as("researcher")
        _study(staff)
        judge, judge_id = _as("judge")
        _assign(staff, judge_id)
        _give(judge)
        url = f"/api/admin/study/JUD/judges/{judge_id}/consent"
        for kind in ("user", "judge"):
            other, _ = _as(kind)
            assert other.get(url).status_code == 403, kind
            assert other.post(f"{url}/ask-again", json={"reason": "x" * 20}).status_code == 403
        assert TestClient(app).get(url).status_code == 401
        admin, _ = _as("admin")
        assert admin.get(url).status_code == 200
        stranger, stranger_id = _as("judge")
        assert staff.get(f"/api/admin/study/JUD/judges/{stranger_id}/consent").status_code == 404


# ─── What leaves, and what never does ────────────────────────────────


class TestTheExportAndTheRecord:
    def test_the_export_says_that_consent_was_given_and_no_more(self, tmp_path):
        admin, admin_id = _as("admin")
        _study(admin)
        yes, yes_id = _as("judge", "Agreed")
        no, no_id = _as("judge", "Not Yet")
        _assign(admin, yes_id)
        _assign(admin, no_id)
        _give(yes)
        result = study_export.export_study("JUD", output_dir=str(tmp_path), exported_by=admin_id)
        with tarfile.open(result["archive"]) as tar:
            names = tar.getnames()

            def load(suffix):
                member = next(n for n in names if n.endswith(suffix))
                return json.load(io.TextIOWrapper(tar.extractfile(member), "utf-8"))

            judging = load("text_judging.json")
            forms = load("consent_forms.json")
            manifest = load("manifest.json")
            everything = b"".join(
                tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()
            )
        assert manifest["versions"]["export_format"] == "11"
        by_judge = {j["judge_actor_id"]: j["consent"] for j in judging["judges"]}
        assert set(by_judge) == {"J-001", "J-002"}
        given = [c for c in by_judge.values() if c["given"]]
        assert len(given) == 1 and set(given[0]) == {"given", "form_version", "given_at_utc"}
        assert given[0]["form_version"] == "1.0"
        assert [c for c in by_judge.values() if not c["given"]] == [{"given": False}]
        # The wording of the form travels; the name and the choice do not.
        assert [f["audience"] for f in forms] == ["judge"]
        assert SIGNED.encode() not in everything
        assert b'named_acknowledgement": true' not in everything

    def test_nothing_in_the_package_deletes_a_consent(self):
        src = pathlib.Path(judge_consent.__file__).read_text()
        assert "DELETE" not in src
        assert src.count("UPDATE judge_consent_records") == 1  # setting one aside
