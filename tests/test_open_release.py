"""The open release (open_release.py): what of a study may be published.

"The judges' ratings of your texts and your questionnaire answers are
published under a code for every participant … Before anything of yours
is released, we send you your own material. You then have 14 days to ask
us to remove passages or to withhold any item entirely."

What is tested is what would be a breach: material of someone who did
not agree, or whose review is still open, or who withdrew; an item that
was withheld; a passage that was removed; a name.
"""

from __future__ import annotations

import io
import json
import logging
import os
import tarfile

import pytest
from fastapi.testclient import TestClient

from elenchus import material_review
from elenchus.db import get_registry
from elenchus.server import app

from .test_material_review import (  # noqa: F401  (the fixture cleans, and gives a canned model)
    DRAFT,
    NAME,
    _both_sessions,
    _clean,
    _close_window,
    _con,
    _enrol,
    _save,
    _session,
    _staff,
    _study,
)

GOOD = {"coverage": 5, "correctness": 6, "concision": 4, "reasoning": 5}
WHY = {d: "A sentence of justification." for d in GOOD}


@pytest.fixture(autouse=True)
def _clean_more(_clean):  # noqa: F811  (the imported fixture, asked for by name)
    reg = get_registry()
    with reg.platform_lock:
        for table in (
            "text_checklist_responses",
            "coverage_checklists",
            "text_condition_guesses",
            "text_pair_rankings",
            "text_pair_assignments",
            "text_ratings",
            "text_assignments",
            "survey_responses",
        ):
            reg.platform_con().execute(f"DELETE FROM {table}")
    exports = os.path.join(os.path.dirname(reg.platform_path), "exports")
    if os.path.isdir(exports):
        for name in os.listdir(exports):
            path = os.path.join(exports, name)
            if os.path.isfile(path):
                os.remove(path)
    yield


def _release(admin: TestClient) -> tuple[dict, dict[str, bytes]]:
    """Build a release and open it: (the route's answer, path → bytes)."""
    r = admin.post("/api/admin/study/REV/release")
    assert r.status_code == 200, r.text
    built = r.json()
    got = admin.get(f"/api/admin/study/REV/releases/{built['name']}")
    assert got.status_code == 200
    files = {}
    with tarfile.open(fileobj=io.BytesIO(got.content)) as tar:
        for member in tar.getmembers():
            if member.isfile():
                files[member.name.split("/", 1)[1]] = tar.extractfile(member).read()
    return built, files


def _judge_everything(admin: TestClient) -> None:
    from elenchus import auth
    from elenchus.db import platform as pdb

    judge_id = pdb.create_actor(
        _con(), kind="judge", email=f"j-{os.urandom(3).hex()}@example.com",
        display_name="Judge Real Name", password_hash=auth.hash_password("pw"),
    )  # fmt: skip
    judge = TestClient(app)
    judge.cookies.set(auth.SESSION_COOKIE, auth.create_session(judge_id))
    assert (
        admin.post(
            "/api/admin/study/REV/text-assignments", json={"judge_actor_id": judge_id}
        ).status_code
        == 200
    )
    for pair in judge.get("/api/judge/pairs").json()["pairs"]:
        for label in ("A", "B"):
            r = judge.post(
                f"/api/judge/pairs/{pair['pair_id']}/rate",
                json={"label": label, "ratings": GOOD, "justifications": WHY},
            )
            assert r.status_code == 200, r.text
        judge.post(f"/api/judge/pairs/{pair['pair_id']}/rank", json={"preferred": "A"})


class TestWhatIsInIt:
    def test_ratings_and_questionnaires_for_everyone_material_only_after_review(self, caplog):
        admin = _staff("admin")
        _study(admin)
        agreed = _enrol(admin, name="Agreed And Finished")
        still = _enrol(admin, name="Still Reviewing")
        declined = _enrol(admin, agree=False, name="Did Not Agree")
        for row in (agreed, still, declined):
            _both_sessions(row)
        _judge_everything(admin)
        # P01 withholds one item, strikes a sentence out of another, and waits out the window.
        assert (
            _save(agreed, withheld=["s2.transcript"], removed={"s1.text": [1]}).status_code == 200
        )
        _close_window(agreed)

        preview = admin.get("/api/admin/study/REV/release").json()
        assert preview["material_released"] == ["P01"]
        assert [p["participant_code"] for p in preview["material_in_review"]] == ["P02"]
        assert (preview["did_not_agree"], preview["withdrew"]) == (1, 0)
        assert preview["releases"] == []

        with caplog.at_level(logging.WARNING, logger="elenchus.open_release"):
            built, files = _release(admin)
        assert "Open release built: study=REV" in caplog.text
        manifest = json.loads(files["manifest.json"])
        assert manifest["complete"] is False and manifest["material_released"] == ["P01"]
        assert (manifest["items_withheld"], manifest["passages_removed"]) == (1, 1)
        assert manifest["items_left_out_for_mismatch"] == []
        assert built["material_in_review"][0]["participant_code"] == "P02"

        # Material: P01's only — and less what they withheld and removed.
        material = sorted(f for f in files if f.startswith("material/"))
        assert all(f.startswith("material/P01/") for f in material), material
        assert "material/P01/session-1/text.txt" in material
        assert "material/P01/session-1/transcript.json" in material
        assert "material/P01/session-2/text.txt" in material
        assert "material/P01/session-2/transcript.json" not in material  # withheld
        text = files["material/P01/session-1/text.txt"].decode()
        assert (
            text == f"Tides rise and fall. {material_review.REMOVED_MARK} The Sun helps a little."
        )
        assert "The Moon drives them." not in text
        turns = json.loads(files["material/P01/session-1/transcript.json"])
        assert {t["speaker"] for t in turns} == {"participant", "model"}
        assert [t["turn"] for t in turns] == sorted(t["turn"] for t in turns)

        # Everyone's ratings and questionnaire-free rows are there under a code.
        ratings = json.loads(files["ratings.json"])
        assert sorted({t["participant_code"] for t in ratings["texts"]}) == ["P01", "P02", "P03"]
        one = ratings["texts"][0]
        assert one["judged_by"][0]["judge"].startswith("J-")
        assert one["judged_by"][0]["ratings"] == GOOD
        assert {r["participant_code"] for r in ratings["rankings"]} == {"P01", "P02", "P03"}
        assert all(r["preferred_period"] in (1, 2) for r in ratings["rankings"])
        people = {p["participant_code"]: p for p in json.loads(files["participants.json"])}
        assert people["P01"]["material_released"] is True
        assert people["P02"]["material_released"] is False and people["P03"]["withdrew"] is None
        assert set(people["P01"]) == {
            "participant_code", "first_condition", "first_topic", "sequence", "allocation",
            "withdrew", "material_released", "screening", "sessions",
        }  # fmt: skip
        assert manifest["versions"]["release_format"] == "3"

        # No name of anyone, anywhere.
        everything = b"".join(files.values()).decode("utf-8", "replace")
        for secret in ("Agreed And Finished", "Still Reviewing", "Did Not Agree", "Judge Real Name",
                       "Admin", "@example.com"):  # fmt: skip
            assert secret not in everything, secret
        # The audit log has the build and the download.
        actions = [
            (r[0], json.loads(r[1]).get("kind"))
            for r in _con()
            .execute(
                "SELECT action, detail FROM audit_log WHERE action LIKE 'export_%' ORDER BY id"
            )
            .fetchall()
        ]
        assert actions == [("export_made", "open_release"), ("export_downloaded", "open_release")]
        shown = admin.get("/api/admin/audit-log").json()
        assert "open release: the material of 1 participant(s), 1 still in review" in json.dumps(
            shown
        )

    def test_screening_answers_and_session_dates_go_with_every_code(self):
        """The PI's decision: they are covariates the analyses use. The
        day of each session, never the time of day; never the name."""
        import re

        admin = _staff("admin")
        _study(admin)
        r = admin.post(
            "/api/admin/study/REV/participants",
            json={
                "display_name": "Screened Person",
                "ontology_experience": "extensive",
                "prior_llm_use": "occasional",
                "nominated_topic": True,
            },
        )
        assert r.status_code == 200, r.text
        row = r.json()
        TestClient(app).post(
            f"/api/participant/{row['page_token']}/consent",
            json={"answers": {"part": True, "open": False}, "typed_name": "Screened Person"},
        )
        _session(row["sessions"][0]["token"])
        opened = TestClient(app).post(f"/api/study/{row['sessions'][1]['token']}").json()
        admin.post(f"/api/admin/study/sessions/{opened['session_id']}/interrupt")
        unscreened = _enrol(admin, agree=False, name="Nothing Recorded")
        _built, files = _release(admin)
        people = {p["participant_code"]: p for p in json.loads(files["participants.json"])}
        me = people["P01"]
        assert me["screening"] == {
            "ontology_experience": "extensive", "prior_llm_use": "occasional",
            "nominated_topic": True,
        }  # fmt: skip
        one, two = me["sessions"]
        assert (one["period"], one["completed"]) == (1, True)
        assert (two["period"], two["completed"]) == (2, False)  # closed as interrupted
        assert {one["condition"], two["condition"]} == {"elenchus", "baseline"}
        assert {one["topic"], two["topic"]} == {"A", "B"} and one["topic"] == me["first_topic"]
        assert all(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", s["date"]) for s in (one, two))
        # Someone with nothing recorded and no session yet: empty, not invented.
        other = people[unscreened["participant_code"]]
        assert other["screening"] == {
            "ontology_experience": None, "prior_llm_use": None, "nominated_topic": False,
        }  # fmt: skip
        assert other["sessions"] == []
        assert b"Screened Person" not in files["participants.json"]
        assert json.loads(files["manifest.json"])["contents"]["participants.json"].endswith(
            "their screening answers and the date of each of their sessions."
        )

    def test_saying_finished_releases_without_waiting(self):
        admin = _staff("admin")
        _study(admin)
        row = _enrol(admin)
        _both_sessions(row)
        assert admin.get("/api/admin/study/REV/release").json()["material_released"] == []
        _save(row, finished=True)
        _built, files = _release(admin)
        assert json.loads(files["manifest.json"])["complete"] is True
        assert files["material/P01/session-1/text.txt"].decode() == DRAFT

    def test_someone_who_withdrew_has_no_material_in_it(self):
        admin = _staff("admin")
        _study(admin)
        kept = _enrol(admin, name="Stopped")
        erased = _enrol(admin, name="Erased")
        _both_sessions(kept)
        _both_sessions(erased)
        _judge_everything(admin)
        _save(kept, finished=True)
        _save(erased, finished=True)
        url = "/api/admin/study/REV/participants/{}/withdraw"
        assert admin.post(url.format(kept["id"]), json={"data": "kept"}).status_code == 200
        r = admin.post(url.format(erased["id"]), json={"data": "erased", "confirm": "P02"})
        assert r.status_code == 200, r.text
        _built, files = _release(admin)
        assert [f for f in files if f.startswith("material/")] == []
        manifest = json.loads(files["manifest.json"])
        assert manifest["withdrew"] == 2 and manifest["material_released"] == []
        listed = {p["participant_code"]: p for p in json.loads(files["participants.json"])}
        assert {c: p["withdrew"] for c, p in listed.items()} == {"P01": "kept", "P02": "erased"}
        # Stopped with the data kept: their answers and dates are still part of the study.
        assert listed["P01"]["screening"] is not None and len(listed["P01"]["sessions"]) == 2
        # Erased: the code, the allocation and the fact — nothing else.
        assert listed["P02"]["screening"] is None and listed["P02"]["sessions"] == []
        # The panel's ratings of both stay, under their codes.
        ratings = json.loads(files["ratings.json"])
        assert sorted({t["participant_code"] for t in ratings["texts"]}) == ["P01", "P02"]
        assert all(t["judged_by"] for t in ratings["texts"])

    def test_an_erasure_takes_earlier_releases_off_the_server(self):
        admin = _staff("admin")
        _study(admin)
        row = _enrol(admin)
        _both_sessions(row)
        _save(row, finished=True)
        _release(admin)
        assert len(admin.get("/api/admin/study/REV/release").json()["releases"]) == 1
        r = admin.post(
            f"/api/admin/study/REV/participants/{row['id']}/withdraw",
            json={"data": "erased", "confirm": "P01"},
        )
        assert (
            r.status_code == 200
            and r.json()["participant"]["withdrawn"]["erased"]["stored_exports"] == 1
        )
        assert admin.get("/api/admin/study/REV/release").json()["releases"] == []
        assert r.json()["export_downloads"]  # the copy already downloaded is named


class TestWhoMayBuildIt:
    def test_administrators_only(self):
        admin = _staff("admin")
        _study(admin)
        row = _enrol(admin)
        _session(row["sessions"][0]["token"])
        name = admin.post("/api/admin/study/REV/release").json()["name"]
        for kind in ("researcher", "judge", "user"):
            other = _staff(kind)
            assert other.get("/api/admin/study/REV/release").status_code == 403, kind
            assert other.post("/api/admin/study/REV/release").status_code == 403, kind
            assert other.get(f"/api/admin/study/REV/releases/{name}").status_code == 403, kind
        assert TestClient(app).post("/api/admin/study/REV/release").status_code == 401
        assert admin.post("/api/admin/study/NOPE/release").status_code == 404
        assert admin.get("/api/admin/study/REV/releases/..%2Fplatform.duckdb").status_code == 404
        assert admin.get("/api/admin/study/REV/releases/nope.tar.gz").status_code == 404

    def test_the_study_export_is_not_a_release_and_is_listed_apart(self):
        admin = _staff("admin")
        _study(admin)
        row = _enrol(admin)
        _session(row["sessions"][0]["token"])
        assert admin.post("/api/admin/study/REV/export").status_code == 200
        admin.post("/api/admin/study/REV/release")
        exports = [e["name"] for e in admin.get("/api/admin/study/REV/exports").json()["exports"]]
        releases = [
            e["name"] for e in admin.get("/api/admin/study/REV/release").json()["releases"]
        ]
        assert len(exports) == 1 and exports[0].startswith("study-REV-")
        assert len(releases) == 1 and releases[0].startswith("release-REV-")
        assert NAME not in json.dumps(releases)
