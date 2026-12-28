"""The five comparative questions: after session 2 only, one per construct
of the EEQ, answered session 1 / session 2 / no difference; the answers stay
on the participant's last page, because the interview starts from them."""

from __future__ import annotations

import io
import json
import re
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from elenchus import questionnaires
from elenchus.server import app
from tests.test_material_review import (  # noqa: F401  (fixture)
    _clean,
    _con,
    _enrol,
    _staff,
    _study,
)

FOUR = ["nasa_tlx", "eeq", "tias", "sus"]
CHOSEN = {"agency": 2, "novelty": 2, "traceability": 1, "completeness": 0, "flow": 1}


@pytest.fixture(autouse=True)
def _no_old_answers(_clean):  # noqa: F811
    _con().execute("DELETE FROM survey_responses")
    yield


def _to_questionnaires(link: str) -> tuple[TestClient, dict]:
    """A session as far as its questionnaires, with a submitted text."""
    p = TestClient(app)
    welcome = p.post(f"/api/study/{link}")
    assert welcome.status_code == 200, welcome.text
    p.post("/api/study/session/begin-tutorial")
    p.post("/api/study/session/begin-task")
    assert p.post("/api/study/session/finish", json={"content": "Tides rise."}).status_code == 200
    return p, p.post("/api/study/session/advance", json={"to_state": "surveyed"}).json()


def _given(p: TestClient, session_id: int) -> list[str]:
    r = p.get(f"/api/study/instruments?session_id={session_id}")
    assert r.status_code == 200, r.text
    return [i["instrument"] for i in r.json()["instruments"]]


def _answer(p: TestClient, session_id: int, instrument: str, responses: dict | None = None):
    items = questionnaires.INSTRUMENTS[instrument]["items"]
    return p.post(
        f"/api/study/session/{session_id}/survey",
        json={
            "instrument": instrument,
            "responses": responses or {i["id"]: i["scale_min"] for i in items},
        },
    )


def _both_sessions(staff: TestClient) -> tuple[dict, dict, TestClient, dict]:
    """(the roster row, session 1, session 2's client, its last screen)."""
    _study(staff)
    row = _enrol(staff)
    p1, s1 = _to_questionnaires(row["sessions"][0]["token"])
    for name in FOUR:
        assert _answer(p1, s1["id"], name).status_code == 200
    p1.post("/api/study/session/advance", json={"to_state": "complete"})
    p2, s2 = _to_questionnaires(row["sessions"][1]["token"])
    for name in FOUR:
        assert _answer(p2, s2["id"], name).status_code == 200
    r = _answer(p2, s2["id"], "eeq_c", CHOSEN)
    assert r.status_code == 200, r.text
    last = p2.post("/api/study/session/advance", json={"to_state": "complete"}).json()
    return row, s1, p2, last


class TestTheQuestions:
    def test_the_wording_the_pi_agreed(self):
        """27 December 2026. A change here is a change to the instrument:
        bump INSTRUMENT_VERSION with it."""
        spec = questionnaires.INSTRUMENTS["eeq_c"]
        assert [(i["id"], i["text"]) for i in spec["items"]] == [
            (
                "agency",
                "In which session did you, rather than the AI, decide more of what the text says?",
            ),
            (
                "novelty",
                "In which session did your own thinking about the topic develop more?",
            ),
            (
                "traceability",
                "For which session could you more easily explain how each statement came to be "
                "in the text?",
            ),
            (
                "completeness",
                "In which session did your text cover more of what matters about its topic?",
            ),
            ("flow", "In which session were you more absorbed in the work?"),
        ]
        for item in spec["items"]:
            assert [(o["value"], o["label"]) for o in item["options"]] == [
                (1, "Session 1"),
                (2, "Session 2 (today)"),
                (0, "No difference"),
            ]
        assert questionnaires.INSTRUMENT_VERSION == "3"

    def test_nothing_in_them_says_which_form_a_session_took(self):
        shown = json.dumps(questionnaires.INSTRUMENTS["eeq_c"]).lower()
        assert not re.search(r"elenchus|baseline|structured|chat|tension|condition", shown)

    def test_every_question_wants_one_of_the_three_answers(self):
        check = questionnaires.validate_responses
        assert check("eeq_c", CHOSEN) == []
        assert check("eeq_c", {**CHOSEN, "flow": 3})
        assert check("eeq_c", {k: v for k, v in CHOSEN.items() if k != "flow"})


class TestWhoIsAsked:
    def test_after_the_second_session_only_and_after_the_other_four(self):
        staff = _staff()
        _study(staff)
        row = _enrol(staff)
        p1, s1 = _to_questionnaires(row["sessions"][0]["token"])
        assert s1["compares_two_sessions"] is False
        assert _given(p1, s1["id"]) == FOUR
        refused = _answer(p1, s1["id"], "eeq_c", CHOSEN)
        assert refused.status_code == 400
        first_last = p1.post("/api/study/session/advance", json={"to_state": "complete"}).json()
        assert first_last["comparison"] is None

        p2, s2 = _to_questionnaires(row["sessions"][1]["token"])
        assert s2["compares_two_sessions"] is True and s2["comparison"] is None
        assert _given(p2, s2["id"]) == [*FOUR, "eeq_c"]
        # Without a session named, the four that every session has.
        plain = p2.get("/api/study/instruments").json()["instruments"]
        assert [i["instrument"] for i in plain] == FOUR
        # Someone else's session is not theirs to ask about.
        assert p2.get(f"/api/study/instruments?session_id={s1['id']}").status_code == 403
        assert p2.get("/api/study/instruments?session_id=999999").status_code == 404

    def test_not_when_the_first_session_ended_without_a_text(self):
        staff = _staff()
        _study(staff)
        row = _enrol(staff)
        p1 = TestClient(app)
        s1 = p1.post(f"/api/study/{row['sessions'][0]['token']}").json()
        sid = p1.get("/api/study/session").json()["id"]
        assert staff.post(f"/api/admin/study/sessions/{sid}/interrupt").status_code == 200, s1
        p2, s2 = _to_questionnaires(row["sessions"][1]["token"])
        assert s2["compares_two_sessions"] is False
        assert _given(p2, s2["id"]) == FOUR
        assert staff.get(f"/api/admin/study/sessions/{s2['id']}/log").json()["questionnaires"][
            "order"
        ] == (FOUR)

    def test_not_on_a_hand_issued_link(self):
        staff = _staff()
        r = staff.post(
            "/api/admin/study/tokens",
            json={"study_id": "REV", "condition": "elenchus", "display_name": "By hand"},
        )
        assert r.status_code == 200, r.text
        p, s = _to_questionnaires(r.json()["token"])
        assert s["compares_two_sessions"] is False and _given(p, s["id"]) == FOUR


class TestWhereTheAnswersGo:
    def test_they_stay_on_the_last_screen_for_the_interview(self):
        _row, _s1, _p2, last = _both_sessions(_staff())
        assert last["state"] == "complete"
        assert [a["answer"] for a in last["comparison"]] == [
            "Session 2",
            "Session 2",
            "Session 1",
            "No difference",
            "Session 1",
        ]
        assert last["comparison"][0]["question"].startswith("In which session did you, rather")

    def test_the_session_log_counts_them(self):
        staff = _staff()
        _row, s1, _p2, last = _both_sessions(staff)
        one = staff.get(f"/api/admin/study/sessions/{s1['id']}/log").json()["questionnaires"]
        two = staff.get(f"/api/admin/study/sessions/{last['id']}/log").json()["questionnaires"]
        assert one == {"order": FOUR, "completed": FOUR, "complete": True}
        assert two == {"order": [*FOUR, "eeq_c"], "completed": [*FOUR, "eeq_c"], "complete": True}

    def test_the_export_and_the_release_carry_them_and_say_how_to_read_them(self):
        admin = _staff("admin")
        _row, _s1, _p2, _last = _both_sessions(admin)
        built = admin.post("/api/admin/study/REV/export")
        assert built.status_code == 200, built.text
        (name,) = [e["name"] for e in admin.get("/api/admin/study/REV/exports").json()["exports"]]
        files = _files(admin.get(f"/api/admin/study/REV/exports/{name}").content)
        manifest = json.loads(files["manifest.json"])
        assert manifest["versions"]["questionnaires"] == {
            "version": "3",
            "order": FOUR,
            "after_session_2": {
                "instrument": "eeq_c",
                "answers": {"1": "Session 1", "2": "Session 2", "0": "No difference"},
            },
        }
        surveys = [json.loads(v) for k, v in files.items() if k.endswith("surveys.json")]
        compared = [r for rows in surveys for r in rows if r["instrument"] == "eeq_c"]
        assert [(r["responses"], r["instrument_version"]) for r in compared] == [(CHOSEN, "3")]

        release = admin.post("/api/admin/study/REV/release").json()
        got = _files(admin.get(f"/api/admin/study/REV/releases/{release['name']}").content)
        rows = [r for r in json.loads(got["questionnaires.json"]) if r["instrument"] == "eeq_c"]
        assert [(r["period"], r["responses"]) for r in rows] == [(2, CHOSEN)]
        says = json.loads(got["manifest.json"])["contents"]["questionnaires.json"]
        assert "`eeq_c`" in says and "0 for no difference" in says


def test_the_last_screen_never_says_to_close_what_it_asks_to_keep_open():
    """The page's own source: with the answers showing, neither sentence
    about closing the window is."""
    page = (Path(questionnaires.__file__).parent / "static" / "index.html").read_text("utf-8")
    start = page.index("'All done — thank you!'")
    last = page[start : page.index("<ComparisonGiven", start)]
    assert last.count("close this window") == 2
    assert "(studySession.comparison ? '.' : '; you can also simply close this window.')" in last
    assert "(studySession.comparison ? '' : ' You can close this window," in last


def _files(archive: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        return {
            m.name.split("/", 1)[1]: tar.extractfile(m).read()
            for m in tar.getmembers()
            if m.isfile() and "/" in m.name
        }
