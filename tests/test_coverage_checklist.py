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
            "checklist_passes",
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


# ─── A pass of its own, after the ratings ────────────────────────────


def _rate_all(judge: TestClient) -> list[int]:
    """Rate and rank every pair in the judge's queue — with no checklist."""
    pair_ids = [p["pair_id"] for p in judge.get("/api/judge/pairs").json()["pairs"]]
    for pair_id in pair_ids:
        for label in ("A", "B"):
            assert _rate(judge, pair_id, label).status_code == 200
        r = judge.post(f"/api/judge/pairs/{pair_id}/rank", json={"preferred": "A"})
        assert r.status_code == 200, r.text
    return pair_ids


def _open_pass(staff: TestClient):
    return staff.post("/api/admin/study/CHK/checklist/open-pass")


def _answer(judge: TestClient, item: dict, value: int = 1):
    return judge.post(
        "/api/judge/checklists",
        json={
            "pair_id": item["pair_id"],
            "label": item["label"],
            "answers": {pt["key"]: value for pt in item["checklist"]["points"]},
        },
    )


class TestAPassOfItsOwn:
    def test_a_judge_rates_everything_with_no_checklist_in_sight(self):
        staff, _ = _as("researcher")
        _study(staff)
        _upload(staff)
        judge, _judge_id, pair_id = _judge(staff)
        view = judge.get(f"/api/judge/pairs/{pair_id}").json()
        assert "checklist" not in json.dumps(view["texts"]) and view["locked"] is False
        for text in view["texts"].values():
            assert set(text) == {"topic_title", "topic_brief", "content", "word_count", "rating"}
        queue = judge.get("/api/judge/pairs").json()
        assert queue["checklist"] == {
            "open": False, "required": 0, "done": 0, "waiting_for_staff": False,
        }  # fmt: skip
        assert judge.get("/api/judge/checklists").json()["items"] == []
        # Rating needs no checklist, and the checklist cannot be answered yet.
        _rate_all(judge)
        r = judge.post(
            "/api/judge/checklists", json={"pair_id": pair_id, "label": "A", "answers": {}}
        )
        assert r.status_code == 400 and "opens once" in r.json()["detail"]["user_message"]
        # Their ratings are in; the pass has not been opened: they wait, and so does the guess.
        queue = judge.get("/api/judge/pairs").json()
        assert (
            queue["checklist"]["waiting_for_staff"] is True and queue["checklist"]["open"] is False
        )
        assert queue["guessing"]["open"] is False
        # Until it opens, a rating can still be revised.
        assert _rate(judge, pair_id, "A").status_code == 200

    def test_it_opens_when_the_staff_close_the_queue_and_locks_the_ratings(self, caplog):
        staff, _ = _as("researcher", "Steve")
        _study(staff)
        _upload(staff)
        judge, _judge_id, pair_id = _judge(staff)
        _rate_all(judge)
        with caplog.at_level(logging.WARNING, logger="elenchus.coverage_checklist"):
            r = _open_pass(staff)
        assert r.status_code == 200 and r.json()["pass"]["opened_by"] == "Steve"
        assert "Checklist pass opened: study=CHK" in caplog.text
        again = _open_pass(staff)
        assert again.status_code == 409 and again.json()["detail"]["status"] == "already_open"
        # The judge now has the checklist, one per text, with that text's own points.
        state = judge.get("/api/judge/checklists").json()
        assert (state["open"], state["required"], state["done"]) == (True, 2, 0)
        seen = {}
        for item in state["items"]:
            assert set(item) == {
                "pair_id",
                "label",
                "topic_title",
                "content",
                "word_count",
                "checklist",
            }
            assert item["content"] and item["checklist"]["answers"] is None
            seen["A" if item["topic_title"] == "Tides" else "B"] = [
                pt["key"] for pt in item["checklist"]["points"]
            ]
        assert seen == {"A": ["moon", "spring"], "B": ["dew", "height", "form"]}
        flat = json.dumps(state)
        for secret in ("Person 0", "P01", "elenchus", "baseline", "CHK", "sha256"):
            assert secret not in flat, secret
        # From now on the ratings and the ranking stand as they are.
        for r in (
            _rate(judge, pair_id, "A"),
            judge.post(f"/api/judge/pairs/{pair_id}/rank", json={"preferred": "B"}),
        ):
            assert r.status_code == 409 and r.json()["detail"]["status"] == "locked"
        assert judge.get(f"/api/judge/pairs/{pair_id}").json()["locked"] is True
        # …and nothing more is assigned in the study.
        other, other_id = _as("judge", "Late Judge")
        r = staff.post("/api/admin/study/CHK/text-assignments", json={"judge_actor_id": other_id})
        assert r.status_code == 409 and r.json()["detail"]["status"] == "checklist_pass_open"

    def test_answering_it_and_then_the_guess_comes_last(self):
        staff, _ = _as("researcher")
        _study(staff)
        _upload(staff)
        judge, _judge_id, pair_id = _judge(staff)
        _rate_all(judge)
        _open_pass(staff)
        first, second = judge.get("/api/judge/checklists").json()["items"]
        for bad in ({}, {"moon": 9, "spring": 0}, {"nope": 1}):
            r = judge.post(
                "/api/judge/checklists",
                json={"pair_id": first["pair_id"], "label": first["label"], "answers": bad},
            )
            assert r.status_code == 400 and r.json()["detail"]["user_message"], bad
        assert _answer(judge, first).status_code == 200
        queue = judge.get("/api/judge/pairs").json()
        assert (queue["checklist"]["done"], queue["checklist"]["required"]) == (1, 2)
        assert queue["guessing"]["open"] is False  # the guess waits for the whole checklist
        r = judge.post(
            "/api/judge/guesses",
            json={"pair_id": pair_id, "label": "A", "guess": "unsure", "confidence": 1},
        )
        assert r.status_code == 400
        assert _answer(judge, second, 0).status_code == 200
        assert (
            _answer(judge, second, 1).status_code == 200
        )  # a revision: a new row, the newest counts
        state = judge.get("/api/judge/checklists").json()
        assert state["done"] == 2
        assert {i["label"]: set(i["checklist"]["answers"].values()) for i in state["items"]} == {
            first["label"]: {1}, second["label"]: {1},
        }  # fmt: skip
        assert _con().execute("SELECT count(*) FROM text_checklist_responses").fetchone()[0] == 3
        assert judge.get("/api/judge/pairs").json()["guessing"]["open"] is True

    def test_a_judge_still_rating_is_not_shown_it_and_is_not_locked(self):
        staff, _ = _as("researcher")
        _study(staff, people=2)
        _upload(staff)
        judge, _judge_id, _first_pair = _judge(staff)
        pair_ids = [p["pair_id"] for p in judge.get("/api/judge/pairs").json()["pairs"]]
        for label in ("A", "B"):
            _rate(judge, pair_ids[0], label)
        judge.post(f"/api/judge/pairs/{pair_ids[0]}/rank", json={"preferred": "A"})
        _open_pass(staff)  # the staff closed the queue while this judge was half-way
        state = judge.get("/api/judge/checklists").json()
        assert state["open"] is False and state["items"] == []
        assert _rate(judge, pair_ids[0], "A").status_code == 200  # still theirs to revise
        for label in ("A", "B"):
            assert _rate(judge, pair_ids[1], label).status_code == 200
        judge.post(f"/api/judge/pairs/{pair_ids[1]}/rank", json={"preferred": "B"})
        state = judge.get("/api/judge/checklists").json()
        assert (state["open"], state["required"]) == (True, 4)
        assert _rate(judge, pair_ids[0], "A").status_code == 409

    def test_a_study_without_a_checklist_has_no_pass(self):
        staff, _ = _as("researcher")
        _study(staff)
        judge, _judge_id, pair_id = _judge(staff)
        _rate_all(judge)
        queue = judge.get("/api/judge/pairs").json()
        assert (
            queue["checklist"]["open"] is False
            and queue["checklist"]["waiting_for_staff"] is False
        )
        assert queue["guessing"]["open"] is True  # nothing stands before the guess
        r = _open_pass(staff)
        assert r.status_code == 409 and r.json()["detail"]["status"] == "no_checklist"
        assert _rate(judge, pair_id, "A").status_code == 200

    def test_the_staff_are_told_when_to_open_it_and_who_has_it_left(self):
        staff, _ = _as("researcher")
        _study(staff)
        _upload(staff)
        judge, _judge_id, _pair = _judge(staff)

        def todo():
            body = staff.get("/api/admin/study/CHK/participants").json()
            return [t for t in body["todo"] if "checklist" in t["text"]]

        def progress():
            listing = staff.get("/api/admin/study/CHK/texts").json()
            (row,) = listing["judges"]
            return (row["texts_rated"], row["checklists"], listing["checklist_pass"])

        assert todo() == [] and progress() == (0, 0, None)
        _rate_all(judge)
        (item,) = todo()
        assert item["who"] == "you" and "open the checklist pass" in item["text"]
        _open_pass(staff)
        (item,) = todo()
        assert item["who"] == "judge" and "Judge One has 2 texts still to do" in item["text"]
        assert progress()[:2] == (2, 0) and progress()[2]["opened_at_utc"].endswith("Z")
        for entry in judge.get("/api/judge/checklists").json()["items"]:
            _answer(judge, entry)
        assert todo() == [] and progress()[:2] == (2, 2)
        for kind in ("user", "judge"):
            other, _ = _as(kind)
            assert other.post("/api/admin/study/CHK/checklist/open-pass").status_code == 403

    def test_a_replaced_checklist_is_asked_again_in_the_pass(self):
        staff, _ = _as("researcher")
        _study(staff)
        _upload(staff)
        judge, _judge_id, _pair = _judge(staff)
        _rate_all(judge)
        _open_pass(staff)
        for entry in judge.get("/api/judge/checklists").json()["items"]:
            _answer(judge, entry)
        changed = json.loads(json.dumps(CHECKLIST))
        changed["version"] = "2"
        changed["topics"]["A"]["points"].append({"key": "range", "text": "Tidal range."})
        assert _upload(staff, changed).status_code == 200
        state = judge.get("/api/judge/checklists").json()
        assert (state["open"], state["done"], state["required"]) == (True, 0, 2)
        assert all(i["checklist"]["answers"] is None for i in state["items"])
        assert _con().execute("SELECT count(*) FROM text_checklist_responses").fetchone()[0] == 2


# ─── What leaves ─────────────────────────────────────────────────────


class TestTheExport:
    def test_the_checklist_and_every_answer_travel_with_the_ratings(self, tmp_path):
        admin, admin_id = _as("admin")
        _study(admin)
        _upload(admin)
        judge, _judge_id, _pair = _judge(admin)
        _rate_all(judge)
        _open_pass(admin)
        given = {}
        for entry in judge.get("/api/judge/checklists").json()["items"]:
            topic = "A" if entry["topic_title"] == "Tides" else "B"
            given[topic] = ANSWERS[topic]
            r = judge.post(
                "/api/judge/checklists",
                json={
                    "pair_id": entry["pair_id"],
                    "label": entry["label"],
                    "answers": ANSWERS[topic],
                },
            )
            assert r.status_code == 200, r.text
        result = study_export.export_study("CHK", output_dir=str(tmp_path), exported_by=admin_id)
        with tarfile.open(result["archive"]) as tar:
            names = tar.getnames()

            def load(suffix):
                member = next(n for n in names if n.endswith(suffix))
                return json.load(io.TextIOWrapper(tar.extractfile(member), "utf-8"))

            judging = load("text_judging.json")
            manifest = load("manifest.json")
        assert manifest["versions"]["export_format"] == "11"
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
