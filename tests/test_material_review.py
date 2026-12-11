"""A participant's review of their own material before open release
(material_review.py, platform migration 0037).

The information letter: "Before anything of yours is released, we send
you your own material. You then have 14 days to ask us to remove passages
or to withhold any item entirely." The review opens by itself when the
participant's last session ends, is done on their own page, and asks
nothing of the session administrator.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import pathlib

import pytest
from fastapi.testclient import TestClient

from elenchus import auth, material_review
from elenchus import server as srv
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app
from elenchus.sim.driver import CannedLLMClient

CONFIG = {"topic_a_title": "Tides", "topic_b_title": "Clouds", "min_gap_hours": 0}
NAME = "Ada Wilhelmina Lovelace-Byron"
DRAFT = "Tides rise and fall. The Moon drives them. The Sun helps a little."
FORM = json.dumps(
    {
        "version": "1",
        "date": "2026-12-11",
        "title": "A form",
        "sections": [
            {
                "statements": [
                    {"key": "part", "required": True, "text": "I agree to take part."},
                    {
                        "key": "open",
                        "required": False,
                        "use": "open_publication",
                        "text": "My texts and transcripts may be published openly.",
                    },
                ]
            }
        ],
    }
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "material_review_choices",
            "material_reviews",
            "withdrawals",
            "consent_records",
            "consent_forms",
            "participant_pages",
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
    monkeypatch.setattr(srv.opponent, "_llm_client", CannedLLMClient())
    yield


def _con():
    return get_registry().platform_con()


def _staff(kind: str = "researcher") -> TestClient:
    actor_id = pdb.create_actor(
        _con(),
        kind=kind,
        email=f"{kind}-{os.urandom(3).hex()}@example.com",
        display_name=kind.title(),
        password_hash=auth.hash_password("pw"),
    )
    c = TestClient(app)
    c.cookies.set(auth.SESSION_COOKIE, auth.create_session(actor_id))
    return c


def _study(staff: TestClient, *, form: bool = True) -> None:
    assert staff.put("/api/admin/study/REV/config", json=CONFIG).status_code == 200
    if form:
        r = staff.post("/api/admin/study/REV/consent/form", json={"content": FORM})
        assert r.status_code == 200, r.text


def _enrol(staff: TestClient, *, agree: bool | None = True, name: str = NAME) -> dict:
    """Enrol someone and (unless `agree` is None) complete their consent
    form, ticking open publication or not."""
    row = staff.post("/api/admin/study/REV/participants", json={"display_name": name}).json()
    if agree is not None:
        r = TestClient(app).post(
            f"/api/participant/{row['page_token']}/consent",
            json={"answers": {"part": True, "open": agree}, "typed_name": name},
        )
        assert r.status_code == 200, r.text
    return row


def _session(link: str, *, end: str = "complete") -> dict:
    """One whole session with a first draft, an exchange and a finished
    text. Returns the last screen's payload."""
    p = TestClient(app)
    assert p.post(f"/api/study/{link}").status_code == 200
    p.post("/api/study/session/begin-tutorial")
    task = p.post("/api/study/session/begin-task").json()
    p.put("/api/study/session/text", json={"content": DRAFT, "trigger": "autosave"})
    assert p.post("/api/study/session/positum").status_code == 200
    r = p.post(f"/api/dialectics/{task['base_id']}/message", json={"message": "I'd add the Sun."})
    assert r.status_code == 200, r.text
    assert p.post("/api/study/session/finish", json={"content": DRAFT}).status_code == 200
    last = p.post("/api/study/session/advance", json={"to_state": "surveyed"}).json()
    if end == "complete":
        last = p.post("/api/study/session/advance", json={"to_state": "complete"}).json()
    return last


def _both_sessions(row: dict) -> dict:
    _session(row["sessions"][0]["token"])
    return _session(row["sessions"][1]["token"])


def _page(row: dict) -> dict:
    return TestClient(app).get(f"/api/participant/{row['page_token']}").json()


def _material(row: dict) -> dict:
    r = TestClient(app).get(f"/api/participant/{row['page_token']}/material")
    assert r.status_code == 200, r.text
    return r.json()


def _save(row: dict, **body):
    return TestClient(app).post(f"/api/participant/{row['page_token']}/material", json=body)


def _participant(row: dict) -> dict:
    return pdb.find_study_participant(_con(), row["id"])


def _close_window(row: dict) -> None:
    """Let fifteen days go by (the test's way of waiting)."""
    with get_registry().platform_lock:
        _con().execute(
            "UPDATE material_reviews SET opened_at_utc = opened_at_utc - INTERVAL 15 DAY, "
            "closes_at_utc = closes_at_utc - INTERVAL 15 DAY WHERE participant_id = ?",
            [row["id"]],
        )


# ─── Passages ────────────────────────────────────────────────────────


class TestPassages:
    @pytest.mark.parametrize(
        "text",
        [
            "One. Two!  Three?\nFour line\n\nFive (really.) Six… Seven",
            "No full stop",
            'He said "stop." Then left.',
            "  leading space, and a list:\n- one\n- two\n",
            "",
        ],
    )
    def test_cutting_a_text_loses_nothing(self, text):
        units = material_review.split_units(text)
        assert "".join(units) == text and all(units)

    def test_sentences_and_lines_are_passages(self):
        assert material_review.split_units("One. Two!  Three?\nFour") == [
            "One. ", "Two!  ", "Three?\n", "Four",
        ]  # fmt: skip

    def test_the_record_is_one_passage_per_claim_and_tension(self):
        units = material_review.record_units(
            {
                "commitments": ["Tides are periodic."],
                "denials": ["Tides are random."],
                "implications": [{"gamma": ["A", "B"], "delta": ["C"], "reason": "because"}],
                "contested": [{"gamma": ["A"], "delta": ["D"], "reason": ""}],
                "open": [],
            }
        )
        assert [u["group"] for u in units] == [
            "What you committed to", "What you denied", "Tensions you accepted",
            "Tensions you contested",
        ]  # fmt: skip
        assert units[2]["text"] == "A; B  ⟶  C  (because)" and units[3]["text"] == "A  ⟶  D"


# ─── It opens by itself ──────────────────────────────────────────────


class TestItOpensByItself:
    def test_when_the_last_session_ends(self, caplog):
        staff = _staff()
        _study(staff)
        row = _enrol(staff)
        assert _page(row)["material"]["state"] == "not_yet"
        after_one = _session(row["sessions"][0]["token"])
        assert after_one["material_review"] is False
        assert _page(row)["material"]["state"] == "not_yet"
        assert _material(row)["items"] == []  # nothing is shown before it opens
        with caplog.at_level(logging.INFO, logger="elenchus.material_review"):
            last = _session(row["sessions"][1]["token"])
        assert last["state"] == "complete" and last["material_review"] is True
        assert "Material review opened: study=REV participant=P01" in caplog.text
        assert "the platform" in caplog.text and NAME not in caplog.text
        summary = _page(row)["material"]
        assert summary["state"] == "open" and summary["window_days"] == 14
        review = material_review.find(_con(), row["id"])
        assert review["opened_by"] is None
        assert (review["closes_at_utc"] - review["opened_at_utc"]).days == 14
        # Nobody had to do anything: the roster has nothing to ask.
        body = staff.get("/api/admin/study/REV/participants").json()
        assert body["participants"][0]["release"]["state"] == "open"
        assert [t for t in body["todo"] if "review" in t["text"]] == []

    def test_not_for_someone_who_did_not_agree_to_open_publication(self):
        staff = _staff()
        _study(staff)
        row = _enrol(staff, agree=False)
        last = _both_sessions(row)
        assert last["material_review"] is False
        assert _page(row)["material"]["state"] == "not_consented"
        assert material_review.find(_con(), row["id"]) is None
        assert _material(row)["items"] == []
        assert _save(row, withheld=[]).status_code == 409

    def test_when_the_last_session_is_closed_as_interrupted(self):
        staff = _staff()
        _study(staff)
        row = _enrol(staff)
        _session(row["sessions"][0]["token"])
        p = TestClient(app)
        opened = p.post(f"/api/study/{row['sessions'][1]['token']}").json()
        assert material_review.find(_con(), row["id"]) is None
        staff.post(f"/api/admin/study/sessions/{opened['session_id']}/interrupt")
        assert _page(row)["material"]["state"] == "open"

    def test_when_consent_comes_after_the_sessions(self):
        """A form uploaded late: the review opens when they complete it."""
        staff = _staff()
        _study(staff, form=False)
        row = _enrol(staff, agree=None)
        _both_sessions(row)
        assert _page(row)["material"]["state"] == "not_consented"
        staff.post("/api/admin/study/REV/consent/form", json={"content": FORM})
        r = TestClient(app).post(
            f"/api/participant/{row['page_token']}/consent",
            json={"answers": {"part": True, "open": True}, "typed_name": NAME},
        )
        assert r.status_code == 200 and r.json()["material"]["state"] == "open"

    def test_not_for_someone_who_has_withdrawn(self):
        staff = _staff("admin")
        _study(staff)
        row = _enrol(staff)
        _session(row["sessions"][0]["token"])
        staff.post(
            f"/api/admin/study/REV/participants/{row['id']}/withdraw", json={"data": "kept"}
        )
        assert material_review.state_of(_con(), _participant(row)) == "withdrawn"
        assert material_review.find(_con(), row["id"]) is None
        assert _material(row)["items"] == []

    def test_a_review_that_could_not_open_is_on_the_to_do_list_with_its_button(self):
        staff = _staff()
        _study(staff)
        row = _enrol(staff)
        _both_sessions(row)
        with get_registry().platform_lock:
            _con().execute(
                "DELETE FROM material_reviews"
            )  # as for someone who finished before 0037
        body = staff.get("/api/admin/study/REV/participants").json()
        assert body["participants"][0]["release"]["state"] == "not_opened"
        (item,) = [t for t in body["todo"] if "review" in t["text"]]
        assert item["who"] == "you" and item["participant_code"] == "P01"
        url = f"/api/admin/study/REV/participants/{row['id']}/review/open"
        assert staff.post(url).json()["release"]["state"] == "open"
        review = material_review.find(_con(), row["id"])
        assert review["opened_by"] is not None
        assert staff.post(url).json()["release"]["opened_at_utc"]  # asked again: nothing moves
        assert material_review.find(_con(), row["id"]) == review
        assert TestClient(app).post(url).status_code == 401


# ─── The participant looks it over ───────────────────────────────────


class TestLookingItOver:
    def _ready(self):
        staff = _staff()
        _study(staff)
        row = _enrol(staff)
        _both_sessions(row)
        return staff, row

    def test_their_material_is_there_in_passages(self):
        _staff_client, row = self._ready()
        view = _material(row)
        keys = [i["key"] for i in view["items"]]
        for key in ("s1.text", "s1.transcript", "s2.text", "s2.transcript"):
            assert key in keys, keys
        text = next(i for i in view["items"] if i["key"] == "s1.text")
        assert "".join(u["text"] for u in text["units"]) == DRAFT and len(text["units"]) == 3
        transcript = next(i for i in view["items"] if i["key"] == "s2.transcript")
        speakers = {u["group"].split(". ", 1)[1] for u in transcript["units"]}
        assert speakers == {"You", "The language model"}
        assert any("I'd add the Sun." in u["text"] for u in transcript["units"])
        assert view["withheld"] == [] and view["removed"] == {}
        assert view["removed_mark"] == material_review.REMOVED_MARK
        # At most one session was the structured one.
        assert sum(i["kind"] == "record" for i in view["items"]) <= 1

    def test_withholding_an_item_and_removing_passages(self, caplog):
        staff, row = self._ready()
        with caplog.at_level(logging.INFO, logger="elenchus.material_review"):
            r = _save(row, withheld=["s2.transcript"], removed={"s1.text": [1, 1, 0]})
        assert r.status_code == 200, r.text
        assert "withheld=1 passages_removed=2 finished=False" in caplog.text
        assert DRAFT[:10] not in caplog.text
        view = r.json()
        assert view["withheld"] == ["s2.transcript"] and view["removed"] == {"s1.text": [0, 1]}
        assert (view["items_withheld"], view["passages_removed"]) == (1, 2)
        # The staff see how much, never which or what.
        release = staff.get("/api/admin/study/REV/participants").json()["participants"][0][
            "release"
        ]
        assert (release["items_withheld"], release["passages_removed"]) == (1, 2)
        assert "s1.text" not in json.dumps(release) and "Tides" not in json.dumps(release)
        # A later save replaces it; both are kept.
        assert _save(row, withheld=[], removed={}).json()["passages_removed"] == 0
        assert _con().execute("SELECT count(*) FROM material_review_choices").fetchone()[0] == 2
        # Passages of a withheld item are not also counted.
        both = _save(row, withheld=["s1.text"], removed={"s1.text": [0]}).json()
        assert both["removed"] == {} and both["items_withheld"] == 1

    def test_what_is_refused(self):
        _staff_client, row = self._ready()
        for body in (
            {"withheld": ["s9.text"]},
            {"removed": {"s9.text": [0]}},
            {"removed": {"s1.text": [99]}},
            {"removed": {"s1.text": [-1]}},
            {"removed": {"s1.text": ["0"]}},
            {"removed": {"s1.text": [True]}},
            {"removed": {"s1.text": 0}},
        ):
            r = _save(row, **body)
            assert r.status_code == 422 and r.json()["detail"]["user_message"], body
        assert _con().execute("SELECT count(*) FROM material_review_choices").fetchone()[0] == 0
        assert TestClient(app).get("/api/participant/not-a-token/material").status_code == 404
        assert (
            TestClient(app).post("/api/participant/not-a-token/material", json={}).status_code
            == 404
        )

    def test_after_fourteen_days_nothing_more_is_changed(self):
        _staff_client, row = self._ready()
        assert _save(row, removed={"s1.text": [2]}).status_code == 200
        participant = _participant(row)
        assert material_review.releasable(_con(), participant) is False
        _close_window(row)
        assert _page(row)["material"]["state"] == "closed"
        r = _save(row, withheld=["s1.text"])
        assert r.status_code == 409 and r.json()["detail"]["status"] == "closed"
        view = _material(row)
        assert view["removed"] == {"s1.text": [2]} and view["items"]  # still theirs to read
        assert material_review.releasable(_con(), participant) is True

    def test_saying_they_have_finished_makes_it_releasable_at_once(self):
        _staff_client, row = self._ready()
        participant = _participant(row)
        assert material_review.releasable(_con(), participant) is False
        r = _save(row, withheld=["s1.transcript"], finished=True)
        assert r.status_code == 200 and r.json()["finished"] is True and r.json()["releasable"]
        assert material_review.releasable(_con(), participant) is True
        # They can still change their mind while the window is open.
        assert _save(row, withheld=[], finished=False).json()["releasable"] is False

    def test_it_is_only_ever_their_own(self):
        staff, row = self._ready()
        other = _enrol(staff, name="Somebody Else")
        _both_sessions(other)
        mine, theirs = _material(row), _material(other)
        assert len(mine["items"]) >= 4 and len(theirs["items"]) >= 4
        _save(row, withheld=["s1.text"])
        assert _material(other)["withheld"] == []
        # The page's first screen says where the review stands, and nothing of the content.
        flat = json.dumps(_page(row)["material"])
        for secret in ("Tides", "Clouds", "Moon", "elenchus", "baseline", NAME, "P01"):
            assert secret not in flat, secret


# ─── Applying the choices ────────────────────────────────────────────


class TestApplying:
    ITEMS = [
        {"key": "s1.text", "kind": "text", "units": [{"group": "", "text": t} for t in ("A. ", "B. ", "C.")]},
        {"key": "s1.transcript", "kind": "transcript", "units": [{"group": "1. You", "text": "Hello."}]},
    ]  # fmt: skip

    def test_withheld_items_go_and_removed_passages_are_marked(self):
        choices = material_review.validate_choices(
            self.ITEMS, {"withheld": ["s1.transcript"], "removed": {"s1.text": [1]}}
        )
        released, mismatched = material_review.apply(self.ITEMS, choices)
        assert mismatched == [] and [i["key"] for i in released] == ["s1.text"]
        assert [u["text"] for u in released[0]["units"]] == [
            "A. ", material_review.REMOVED_MARK + " ", "C.",
        ]  # fmt: skip
        assert released[0]["passages_removed"] == 1
        # No choices at all: everything, as it is.
        everything, _ = material_review.apply(self.ITEMS, None)
        assert [i["key"] for i in everything] == ["s1.text", "s1.transcript"]

    def test_a_mismatch_never_releases_more_than_was_agreed(self):
        choices = material_review.validate_choices(self.ITEMS, {"removed": {"s1.text": [1]}})
        changed = json.loads(json.dumps(self.ITEMS))
        changed[0]["units"][1]["text"] = "Something else. "
        released, mismatched = material_review.apply(changed, choices)
        assert mismatched == ["s1.text"] and [i["key"] for i in released] == ["s1.transcript"]
        shorter = [{**self.ITEMS[0], "units": self.ITEMS[0]["units"][:1]}, self.ITEMS[1]]
        assert material_review.apply(shorter, choices)[1] == ["s1.text"]


class TestTheRules:
    def test_nothing_in_the_package_changes_or_removes_a_review(self):
        import re

        import elenchus

        root = pathlib.Path(elenchus.__file__).parent
        for path in root.rglob("*.py"):
            text = path.read_text()
            assert not re.search(r"(DELETE\s+FROM|UPDATE)\s+material_review", text, re.I), path
