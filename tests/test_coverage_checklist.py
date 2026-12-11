"""The judges' coverage checklist (coverage_checklist.py, platform
migration 0036).

The judges' letter: "For each text, you complete a short checklist of
points drawn from published documentation on the topic." The checklist is
the study team's file; a judge answers it with the ratings of a text, in
the same submission, and every answer is stamped with the checklist it
answered.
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

from elenchus import auth, coverage_checklist, study_export
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

CONFIG = {"topic_a_title": "Tides", "topic_b_title": "Clouds", "min_gap_hours": 0}
GOOD = {"coverage": 5, "correctness": 6, "concision": 4, "reasoning": 5}
WHY = {d: "A sentence about it." for d in GOOD}
CHECKLIST = {
    "version": "1",
    "name": "Coverage",
    "instructions": "Say how far the text covers each point.",
    "options": ["not covered", "partly covered", "covered"],
    "topics": {
        "A": {
            "points": [
                {"key": "moon", "text": "The Moon causes tides."},
                {"key": "spring", "text": "Spring and neap tides."},
            ]
        },
        "B": {
            "points": [
                {"key": "dew", "text": "Clouds form at the dew point."},
                {"key": "height", "text": "Classified by height."},
                {"key": "form", "text": "Heaped and layered forms."},
            ]
        },
    },
}
ANSWERS = {"A": {"moon": 2, "spring": 0}, "B": {"dew": 1, "height": 2, "form": 0}}


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "text_checklist_responses",
            "coverage_checklists",
            "withdrawals",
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


def _upload(staff: TestClient, checklist: dict = CHECKLIST):
    return staff.post("/api/admin/study/CHK/checklist", json={"content": json.dumps(checklist)})


def _study(staff: TestClient, *, people: int = 1) -> None:
    assert staff.put("/api/admin/study/CHK/config", json=CONFIG).status_code == 200
    for i in range(people):
        person = staff.post(
            "/api/admin/study/CHK/participants", json={"display_name": f"Person {i}"}
        ).json()
        for planned in person["sessions"]:
            p = TestClient(app)
            assert p.post(f"/api/study/{planned['token']}").status_code == 200
            p.post("/api/study/session/begin-tutorial")
            p.post("/api/study/session/begin-task")
            text = f"A text on {planned['topic_title']}."
            assert p.post("/api/study/session/finish", json={"content": text}).status_code == 200
            for state in ("surveyed", "complete"):
                p.post("/api/study/session/advance", json={"to_state": state})


def _judge(staff: TestClient, name: str = "Judge One") -> tuple[TestClient, int, int]:
    judge, judge_id = _as("judge", name)
    r = staff.post("/api/admin/study/CHK/text-assignments", json={"judge_actor_id": judge_id})
    assert r.status_code == 200, r.text
    pair_id = judge.get("/api/judge/pairs").json()["pairs"][0]["pair_id"]
    return judge, judge_id, pair_id


def _topic_of_label(judge: TestClient, pair_id: int, label: str) -> str:
    """Which topic a label's text is on, from what the judge can see."""
    title = judge.get(f"/api/judge/pairs/{pair_id}").json()["texts"][label]["topic_title"]
    return "A" if title == "Tides" else "B"


def _rate(judge: TestClient, pair_id: int, label: str, checklist=None):
    body = {"label": label, "ratings": GOOD, "justifications": WHY}
    if checklist is not None:
        body["checklist"] = checklist
    return judge.post(f"/api/judge/pairs/{pair_id}/rate", json=body)


# ─── The file ────────────────────────────────────────────────────────


class TestTheFile:
    def test_uploading_it(self, caplog):
        staff, _ = _as("researcher", "Brad")
        assert staff.put("/api/admin/study/CHK/config", json=CONFIG).status_code == 200
        assert staff.get("/api/admin/study/CHK/checklist").json()["checklist"] is None
        with caplog.at_level(logging.INFO, logger="elenchus.coverage_checklist"):
            r = _upload(staff)
        assert r.status_code == 200, r.text
        info = r.json()["checklist"]
        assert info["version"] == "1" and info["points"] == {"A": 2, "B": 3}
        assert info["options"] == CHECKLIST["options"] and info["uploaded_by"] == "Brad"
        assert info["earlier_versions"] == 0 and len(info["sha256"]) == 64
        assert "Coverage checklist uploaded: study=CHK" in caplog.text
        (row,) = (
            _con()
            .execute("SELECT subject, detail FROM audit_log WHERE action = 'upload'")
            .fetchall()
        )
        assert row[0] == "coverage checklist for CHK"
        assert json.loads(row[1])["kind"] == "coverage_checklist"
        again = _upload(staff)
        assert again.status_code == 409 and again.json()["detail"]["status"] == "unchanged"
        r = _upload(staff, {**CHECKLIST, "version": "2"})
        assert r.json()["checklist"]["earlier_versions"] == 1

    def test_what_a_file_must_be(self):
        def refused(**changes):
            with pytest.raises(coverage_checklist.ChecklistError) as e:
                coverage_checklist.parse(json.dumps({**CHECKLIST, **changes}))
            return str(e.value)

        assert "empty" in str(
            pytest.raises(coverage_checklist.ChecklistError, coverage_checklist.parse, " ").value
        )
        assert "JSON" in str(
            pytest.raises(coverage_checklist.ChecklistError, coverage_checklist.parse, "{").value
        )
        assert '"A" and "B"' in refused(topics={"A": CHECKLIST["topics"]["A"]})
        assert '"A" and "B"' in refused(topics={**CHECKLIST["topics"], "C": {"points": []}})
        assert "at least one" in refused(topics={**CHECKLIST["topics"], "B": {"points": []}})
        assert "version" in refused(version="")
        assert "two to" in refused(options=["only one"])
        assert "same label" in refused(options=["yes", "yes"])
        dup = {"points": [{"key": "x", "text": "One."}, {"key": "x", "text": "Two."}]}
        assert "two points" in refused(topics={**CHECKLIST["topics"], "A": dup})
        bad_key = {"points": [{"key": "Not A Key", "text": "One."}]}
        assert "lower-case" in refused(topics={**CHECKLIST["topics"], "A": bad_key})
        # The options are optional: covered or not.
        spec = coverage_checklist.parse(
            json.dumps({k: v for k, v in CHECKLIST.items() if k != "options"})
        )
        assert spec["options"] == ["not covered", "covered"]
        assert [p["number"] for p in spec["topics"]["B"]["points"]] == [1, 2, 3]

    def test_the_documented_practice_checklist_is_a_valid_one(self):
        path = pathlib.Path(__file__).parent.parent / "docs" / "coverage-checklist-example.json"
        spec = coverage_checklist.parse(path.read_text(encoding="utf-8"))
        assert "practice" in spec["name"].lower() and len(spec["options"]) == 3
        assert all(len(spec["topics"][t]["points"]) == 3 for t in "AB")

    def test_only_staff_upload_it(self):
        staff, _ = _as("researcher")
        assert staff.put("/api/admin/study/CHK/config", json=CONFIG).status_code == 200
        for kind in ("user", "judge"):
            other, _ = _as(kind)
            assert _upload(other).status_code == 403, kind
            assert other.get("/api/admin/study/CHK/checklist").status_code == 403
        assert _upload(TestClient(app)).status_code == 401
        r = staff.post("/api/admin/study/NOPE/checklist", json={"content": json.dumps(CHECKLIST)})
        assert r.status_code == 404
        assert (
            staff.post("/api/admin/study/CHK/checklist", json={"content": "{"}).status_code == 422
        )


# ─── The judge completes it with the ratings ─────────────────────────


class TestTheJudgesTask:
    def test_each_text_shows_the_points_of_its_own_topic(self):
        staff, _ = _as("researcher")
        _study(staff)
        _upload(staff)
        judge, _judge_id, pair_id = _judge(staff)
        view = judge.get(f"/api/judge/pairs/{pair_id}").json()
        seen = {}
        for label in ("A", "B"):
            text = view["texts"][label]
            c = text["checklist"]
            assert set(c) == {"instructions", "options", "points", "answers"}
            assert c["answers"] is None and c["options"] == CHECKLIST["options"]
            seen["A" if text["topic_title"] == "Tides" else "B"] = [p["key"] for p in c["points"]]
        assert seen == {"A": ["moon", "spring"], "B": ["dew", "height", "form"]}
        # Still nothing about a text that says who wrote it or how. (The
        # rubric block names the two conditions, as the options of the guess.)
        flat = json.dumps(view["texts"])
        for secret in ("Person 0", "P01", "elenchus", "baseline", "CHK", "sha256"):
            assert secret not in flat, secret

    def test_a_text_is_not_rated_without_it(self):
        staff, _ = _as("researcher")
        _study(staff)
        _upload(staff)
        judge, _judge_id, pair_id = _judge(staff)
        topic = _topic_of_label(judge, pair_id, "A")
        good = ANSWERS[topic]
        other = ANSWERS["B" if topic == "A" else "A"]
        for bad in (None, {}, other, {**good, "extra": 1}, {k: 9 for k in good},
                    {k: True for k in good}, {k: "covered" for k in good}):  # fmt: skip
            r = _rate(judge, pair_id, "A", bad)
            assert r.status_code == 400 and r.json()["detail"]["user_message"], bad
        assert _con().execute("SELECT count(*) FROM text_ratings").fetchone()[0] == 0
        assert _rate(judge, pair_id, "A", good).status_code == 200
        view = judge.get(f"/api/judge/pairs/{pair_id}").json()
        assert view["texts"]["A"]["checklist"]["answers"] == good
        assert view["rated"] == {"A": True, "B": False}

    def test_a_revision_is_a_new_row_and_the_newest_counts(self):
        staff, _ = _as("researcher")
        _study(staff)
        _upload(staff)
        judge, _judge_id, pair_id = _judge(staff)
        topic = _topic_of_label(judge, pair_id, "A")
        first = ANSWERS[topic]
        revised = {k: 1 for k in first}
        _rate(judge, pair_id, "A", first)
        _rate(judge, pair_id, "A", revised)
        view = judge.get(f"/api/judge/pairs/{pair_id}").json()
        assert view["texts"]["A"]["checklist"]["answers"] == revised
        rows = (
            _con()
            .execute(
                "SELECT answers, checklist_version, topic FROM text_checklist_responses ORDER BY id"
            )
            .fetchall()
        )
        assert [json.loads(r[0]) for r in rows] == [first, revised]
        assert {(r[1], r[2]) for r in rows} == {("1", topic)}

    def test_a_study_without_a_checklist_asks_for_none(self):
        staff, _ = _as("researcher")
        _study(staff)
        judge, _judge_id, pair_id = _judge(staff)
        view = judge.get(f"/api/judge/pairs/{pair_id}").json()
        assert view["texts"]["A"]["checklist"] is None
        assert _rate(judge, pair_id, "A").status_code == 200
        assert _con().execute("SELECT count(*) FROM text_checklist_responses").fetchone()[0] == 0

    def test_a_replaced_checklist_asks_again_and_keeps_what_was_answered(self):
        staff, _ = _as("researcher")
        _study(staff)
        _upload(staff)
        judge, _judge_id, pair_id = _judge(staff)
        for label in ("A", "B"):
            assert (
                _rate(
                    judge, pair_id, label, ANSWERS[_topic_of_label(judge, pair_id, label)]
                ).status_code
                == 200
            )
        judge.post(f"/api/judge/pairs/{pair_id}/rank", json={"preferred": "A"})

        def progress():
            (row,) = staff.get("/api/admin/study/CHK/texts").json()["judges"]
            return (row["texts_rated"], row["checklists"])

        def todo():
            body = staff.get("/api/admin/study/CHK/participants").json()
            return [t["text"] for t in body["todo"] if t["who"] == "judge"]

        assert progress() == (2, 2) and todo() == []
        changed = json.loads(json.dumps(CHECKLIST))
        changed["version"] = "2"
        changed["topics"]["A"]["points"].append({"key": "range", "text": "Tidal range."})
        assert _upload(staff, changed).status_code == 200
        assert progress() == (2, 0)
        (item,) = todo()
        assert "Judge One rated 2 texts without the current coverage checklist" in item
        view = judge.get(f"/api/judge/pairs/{pair_id}").json()
        assert all(view["texts"][label]["checklist"]["answers"] is None for label in "AB")
        assert _con().execute("SELECT count(*) FROM text_checklist_responses").fetchone()[0] == 2
        # The old answers no longer fit; the new ones are taken.
        topic = _topic_of_label(judge, pair_id, "A")
        assert _rate(judge, pair_id, "A", ANSWERS[topic]).status_code == (
            400 if topic == "A" else 200
        )


# ─── What leaves ─────────────────────────────────────────────────────


class TestTheExport:
    def test_the_checklist_and_every_answer_travel_with_the_ratings(self, tmp_path):
        admin, admin_id = _as("admin")
        _study(admin)
        _upload(admin)
        judge, _judge_id, pair_id = _judge(admin)
        given = {}
        for label in ("A", "B"):
            topic = _topic_of_label(judge, pair_id, label)
            given[topic] = ANSWERS[topic]
            _rate(judge, pair_id, label, ANSWERS[topic])
        result = study_export.export_study("CHK", output_dir=str(tmp_path), exported_by=admin_id)
        with tarfile.open(result["archive"]) as tar:
            names = tar.getnames()

            def load(suffix):
                member = next(n for n in names if n.endswith(suffix))
                return json.load(io.TextIOWrapper(tar.extractfile(member), "utf-8"))

            judging = load("text_judging.json")
            manifest = load("manifest.json")
        assert manifest["versions"]["export_format"] == "10"
        (checklist,) = judging["coverage_checklists"]
        assert checklist["version"] == "1" and checklist["uploaded_by"].startswith("R-")
        assert [p["key"] for p in checklist["spec"]["topics"]["B"]["points"]] == [
            "dew", "height", "form",
        ]  # fmt: skip
        exported = {}
        for text in judging["texts"]:
            (assignment,) = text["assignments"]
            (response,) = assignment["checklists"]
            assert response["checklist_sha256"] == checklist["sha256"]
            exported[response["topic"]] = response["answers"]
        assert exported == given

    def test_nothing_in_the_package_deletes_a_checklist_or_an_answer(self):
        """…but for a judge's own answers, erased with their ratings if
        they withdraw and ask for it (withdrawal.py)."""
        import re

        import elenchus

        root = pathlib.Path(elenchus.__file__).parent
        for path in root.rglob("*.py"):
            text = path.read_text()
            assert not re.search(r"DELETE\s+FROM\s+coverage_checklists", text, re.I), path
            assert not re.search(
                r"UPDATE\s+(coverage_checklists|text_checklist_responses)", text, re.I
            ), path
            if path.name != "withdrawal.py":
                assert not re.search(r"DELETE\s+FROM\s+text_checklist_responses", text, re.I), path
