"""The Study Runbook's practice run, as a test.

`docs/study-runbook.md` promises that someone with an **admin account and
nothing else** — no shell on the server, nobody to ask — can do a complete
run-through: set up a practice study with a five-minute task, enrol,
watch a second link refuse to open early, do both sessions (reload,
close and reopen mid-task), close a drop-out, create a judge and have
them rate and revise, export, download the archive and find their own
data in it, take a backup, and see what it cost.

This walks exactly those steps. If a step here has to change, the
runbook's practice run has to change with it.
"""

from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import tarfile

import pytest
from fastapi.testclient import TestClient

from elenchus import auth
from elenchus import server as srv
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app
from elenchus.sim.driver import CannedLLMClient


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "consent_records",
            "consent_forms",
            "probe_results",
            "probe_runs",
            "probe_sets",
            "model_checks",
            "study_model_designations",
            "session_clock_adjustments",
            "session_log_entries",
            "session_deviations",
            "interview_transcripts",
            "audit_log",
            "text_ratings",
            "text_assignments",
            "study_participants",
            "study_configs",
            "study_texts",
            "survey_responses",
            "participant_session_tokens",
            "invites",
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


def _ok(response, *codes):
    assert response.status_code in (codes or (200,)), (
        f"{response.request.method} {response.request.url} → "
        f"{response.status_code} {response.text[:300]}"
    )
    return response.json()


@pytest.fixture(autouse=True)
def _canned_model(monkeypatch):
    """The practice run talks to the AI twice (Begin dialogue in the
    tutorial, one message); the canned client answers for free."""
    monkeypatch.setattr(srv.opponent, "_llm_client", CannedLLMClient())


def _answer_questionnaires(who: TestClient, session_id: int) -> list[str]:
    """Every questionnaire the page gives in this session, mid-scale."""
    given = _ok(who.get(f"/api/study/instruments?session_id={session_id}"))["instruments"]
    for instrument in given:
        answers = {i["id"]: (i["scale_min"] + i["scale_max"]) // 2 for i in instrument["items"]}
        _ok(
            who.post(
                f"/api/study/session/{session_id}/survey",
                json={"instrument": instrument["instrument"], "responses": answers},
            )
        )
    return [instrument["instrument"] for instrument in given]


def test_the_runbooks_practice_run_needs_only_an_admin_account():
    con = get_registry().platform_con()
    admin_id = pdb.create_actor(
        con,
        kind="admin",
        email="admin@example.org",
        display_name="Practice Admin",
        password_hash=auth.hash_password("not-used"),
    )
    admin = TestClient(app)
    admin.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin_id))

    # 1. TRAINING: two topics, no gap, a five-minute task — from the Study tab.
    config = _ok(
        admin.put(
            "/api/admin/study/TRAINING/config",
            json={
                "topic_a_title": "Kinds of tides",
                "topic_a_brief": "Spring, neap, diurnal.",
                "topic_b_title": "Kinds of clouds",
                "topic_b_brief": "Cumulus, stratus, cirrus.",
                "min_gap_hours": 0,
                "task_minutes": 5,
            },
        )
    )
    assert config["task_minutes"] == 5

    # 2. Enrol; session 2 is waiting on session 1.
    person = _ok(
        admin.post(
            "/api/admin/study/TRAINING/participants", json={"display_name": "Practice Person"}
        )
    )
    first, second = person["sessions"]
    roster = _ok(admin.get("/api/admin/study/TRAINING/participants"))["participants"][0]
    assert roster["sessions"][1]["gate"]["reason"] == "first_not_started"

    # 3. Their link — the one thing that is sent — opens a page of their
    # own: session 1 can be started, session 2 says why it cannot, and
    # nothing says what either session will be about.
    their_link = f"/api/participant/{person['page_token']}"
    assert roster["page_token"] == person["page_token"]

    def their_page():
        return _ok(TestClient(app).get(their_link))["sessions"]

    one, two_ = their_page()
    assert (one["state"], one["start"]) == ("ready", first["token"])
    assert (two_["state"], two_["reason"]) == ("waiting", "first_not_started")
    assert "Kinds of" not in TestClient(app).get(their_link).text
    # (Session 2's own link, opened early, is refused with a message.)
    early = TestClient(app).post(f"/api/study/{second['token']}")
    assert early.status_code == 409 and early.json()["detail"]["user_message"]

    # 4–6. Session 1: tutorial, task on the short clock; the text survives a
    # reload and closing the window.
    window = TestClient(app)
    _ok(window.post(f"/api/study/{one['start']}"))
    tutorial = _ok(window.post("/api/study/session/begin-tutorial"))
    # The conversation is locked until a first draft has opened it.
    assert tutorial["positum_done"] is False
    practice = tutorial["practice_base_id"]
    assert (
        window.post(f"/api/dialectics/{practice}/message", json={"message": "hi"}).status_code
        == 409
    )
    _ok(window.put("/api/study/session/text", json={"content": "Clouds are water. They float."}))
    opened = _ok(window.post("/api/study/session/positum"))
    assert opened["session"]["positum_done"] is True and opened["response"]
    _ok(
        window.post(
            f"/api/dialectics/{practice}/message", json={"message": "I'd add that they move."}
        )
    )
    # The tutorial asks for an edit, sent by itself.
    edited = "Clouds are water. They float. They move with the wind."
    _ok(window.put("/api/study/session/text", json={"content": edited}))
    assert _ok(window.get("/api/study/session/text"))["read_content"] != edited
    sent = _ok(
        window.post(
            f"/api/dialectics/{practice}/message",
            json={"message": "I've revised my text.", "context": {"action": "revise"}},
        )
    )
    assert sent["text_read"] == edited
    task = _ok(window.post("/api/study/session/begin-task"))
    assert task["task_minutes"] == 5 and task["soft_warning_minutes"] == [1, 5]
    assert task["positum_done"] is False and task["positum_min"] == {"words": 50, "sentences": 3}
    _ok(window.put("/api/study/session/text", json={"content": "Tides rise and fall."}))
    short = window.post("/api/study/session/positum")
    assert short.status_code == 422 and "50 words" in short.json()["detail"]["user_message"]
    _ok(
        window.put(
            "/api/study/session/text",
            json={"content": "Tides rise and fall. The Moon drives them. The Sun helps."},
        )
    )
    _ok(window.post("/api/study/session/positum"))
    assert "Tides rise" in _ok(window.get("/api/study/session/text"))["content"]
    reopened = TestClient(app)
    again = their_page()[0]
    assert again["state"] == "in_progress"  # the page offers Continue
    _ok(reopened.post(f"/api/study/{again['start']}"))
    resumed = _ok(reopened.get("/api/study/session"))
    assert resumed["state"] == "active" and resumed["positum_done"] is True
    assert "Tides rise" in _ok(reopened.get("/api/study/session/text"))["content"]

    # 7. The clock runs out: the task ends by itself, the text goes in as it
    # stands, and the link now leads past the task, not back into it.
    reg = get_registry()
    with reg.platform_lock:
        reg.platform_con().execute(
            "UPDATE sessions SET state_changed_at = state_changed_at - INTERVAL (?) MINUTE "
            "WHERE id = ?",
            [6, task["id"]],
        )
    done = _ok(reopened.get("/api/study/session"))
    assert done["state"] == "post_session" and done["text_submitted"] and done["timed_out"]
    assert reopened.put("/api/study/session/text", json={"content": "too late"}).status_code == 409

    # 8. The questionnaires.
    assert _answer_questionnaires(reopened, done["id"]) == ["nasa_tlx", "eeq", "tias", "sus"]
    for state in ("surveyed", "complete"):
        last_screen = _ok(reopened.post("/api/study/session/advance", json={"to_state": state}))
    # The last screen leads back to their page, where session 2 now starts.
    assert last_screen["state"] == "complete"
    assert last_screen["participant_page_token"] == person["page_token"]
    one, two_ = their_page()
    assert one["state"] == "done" and (two_["state"], two_["start"]) == ("ready", second["token"])

    # 9. The roster: session 1 complete with its text; session 2 no longer held.
    sessions = _ok(admin.get("/api/admin/study/TRAINING/participants"))["participants"][0][
        "sessions"
    ]
    assert sessions[0]["session_state"] == "complete" and sessions[0]["text_submitted"]
    assert sessions[1]["gate"] is None

    # 10. Session 2 now opens. Before it ends, the clock is practised from
    # the researcher's window: pause (the participant's page is told, and
    # the task takes no turn), resume, and a minute given back — which is
    # logged as a deviation, and is refused once it would reach half the
    # task. Then the task is ended by hand, with a very short text (the
    # page warns about the length; the server takes it), and the session
    # log is filled in.
    two = TestClient(app)
    _ok(two.post(f"/api/study/{two_['start']}"))
    _ok(two.post("/api/study/session/begin-tutorial"))
    on_task = _ok(two.post("/api/study/session/begin-task"))
    clock_url = f"/api/admin/study/sessions/{on_task['id']}/clock"

    def session_two():
        roster = _ok(admin.get("/api/admin/study/TRAINING/participants"))
        return roster["participants"][0]["sessions"][1]

    assert session_two()["clock"]["task_seconds"] == 300
    assert _ok(admin.post(f"{clock_url}/pause", json={}))["clock"]["paused"] is True
    assert _ok(two.get("/api/study/session/clock"))["paused"] is True
    refused = two.post(f"/api/dialectics/{on_task['base_id']}/message", json={"message": "hi"})
    assert refused.status_code == 409 and refused.json()["detail"]["task_paused"] is True
    resumed_clock = _ok(admin.post(f"{clock_url}/resume"))
    assert resumed_clock["clock"]["paused"] is False
    assert [a["kind"] for a in resumed_clock["adjustments"]] == ["pause"]
    # (A couple of minutes have gone by on the participant's clock.)
    with reg.platform_lock:
        reg.platform_con().execute(
            "UPDATE sessions SET state_changed_at = state_changed_at - INTERVAL 2 MINUTE "
            "WHERE id = ?",
            [on_task["id"]],
        )
    too_much = admin.post(
        f"{clock_url}/give-back", json={"minutes": 3, "reason": "A practice interruption."}
    )
    assert too_much.status_code == 422
    assert "at most 2 more minutes" in too_much.json()["detail"]["user_message"]
    given = _ok(
        admin.post(
            f"{clock_url}/give-back", json={"minutes": 1, "reason": "A practice interruption."}
        )
    )
    assert given["clock"]["time_given_back_seconds"] == 60
    assert _ok(two.get("/api/study/session/clock"))["time_given_back_seconds"] == 60
    row_two = session_two()
    assert [d["kind"] for d in row_two["deviations"]] == ["technical_failure"]
    assert row_two["deviations"][0]["minutes"] == 1 and row_two["log"] is None

    ended = _ok(
        two.post("/api/study/session/finish", json={"content": "Clouds are grouped by height."})
    )
    assert ended["state"] == "post_session" and not ended["timed_out"]
    # The four questionnaires again and, after a second session, the five
    # questions comparing the two; the last screen keeps the answers.
    _ok(two.post("/api/study/session/advance", json={"to_state": "surveyed"}))
    assert _answer_questionnaires(two, on_task["id"])[-1] == "eeq_c"
    finished = _ok(two.post("/api/study/session/advance", json={"to_state": "complete"}))
    assert [a["answer"] for a in finished["comparison"]] == ["Session 1"] * 5

    log_url = f"/api/admin/study/sessions/{on_task['id']}/log"
    sheet = _ok(admin.get(log_url))
    assert sheet["participant_code"] == "P01" and sheet["period"] == 2
    assert sheet["text"]["submitted"] and sheet["text"]["submitted_by"] == "participant"
    assert sheet["questionnaires"]["complete"] and len(sheet["questionnaires"]["order"]) == 5
    assert sheet["clock"]["pause_count"] == 1 and sheet["entry"] is None
    unanswered = admin.post(log_url, json={"remarks": "Nothing to report."})
    assert unanswered.status_code == 422
    saved = _ok(admin.post(log_url, json={"consent_confirmed": True, "remarks": "A practice."}))
    assert saved["entry"]["logged_by_name"] == "Practice Admin"
    assert session_two()["log"]["consent_confirmed"] is True

    # 11. A drop-out, closed as interrupted.
    dropout = _ok(
        admin.post("/api/admin/study/TRAINING/participants", json={"display_name": "Drop Out"})
    )
    gone = TestClient(app)
    _ok(gone.post(f"/api/study/{dropout['sessions'][0]['token']}"))
    _ok(gone.post("/api/study/session/begin-tutorial"))
    _ok(
        admin.post(
            f"/api/admin/study/sessions/{_ok(gone.get('/api/study/session'))['id']}/interrupt"
        )
    )

    # 12. The admin makes a practice judge — carelessly, without an email —
    # who signs up from the link, rates a text, and revises the rating.
    invite = _ok(admin.post("/api/admin/invites", json={"role": "judge"}))
    judge = TestClient(app)
    assert _ok(judge.get(f"/api/auth/invites/{invite['token']}"))["needs_email"] is True
    # The runbook says to sign the judge up under an address that isn't
    # already an account's: the admin's own is refused, in plain words,
    # and the invite is still good afterwards.
    refused = judge.post(
        "/api/auth/signup",
        json={
            "token": invite["token"],
            "email_override": "admin@example.org",
            "display_name": "Practice Judge",
            "password": "a-practice-password",
            "accept_terms": True,
        },
    )
    assert refused.status_code == 409, refused.text
    assert "already exists" in refused.json()["detail"]
    _ok(
        judge.post(
            "/api/auth/signup",
            json={
                "token": invite["token"],
                "email_override": "judge@example.org",
                "display_name": "Practice Judge",
                "password": "a-practice-password",
                "accept_terms": True,
            },
        )
    )
    judge_id = _ok(admin.get("/api/admin/study/judges"))["judges"][0]["id"]
    assigned = _ok(
        admin.post("/api/admin/study/TRAINING/text-assignments", json={"judge_actor_id": judge_id})
    )
    assert assigned["created"] == 1  # one participant with both texts = one pair
    (pair,) = _ok(judge.get("/api/judge/pairs"))["pairs"]
    view = _ok(judge.get(f"/api/judge/pairs/{pair['pair_id']}"))
    assert not {"condition", "participant_code", "period", "session_id", "text_id"} & set(view)
    why = {d["key"]: "a practice justification" for d in view["rubric"]["dimensions"]}
    for score in (4, 5):  # rate both texts, then revise A
        for label in ("A", "B") if score == 4 else ("A",):
            _ok(
                judge.post(
                    f"/api/judge/pairs/{pair['pair_id']}/rate",
                    json={
                        "label": label,
                        "ratings": {d["key"]: score for d in view["rubric"]["dimensions"]},
                        "justifications": why,
                    },
                )
            )
    _ok(judge.post(f"/api/judge/pairs/{pair['pair_id']}/rank", json={"preferred": "A"}))
    # The guessing pass opens only now, with the queue done.
    todo = _ok(judge.get("/api/judge/guesses"))
    assert todo["open"] is True and len(todo["items"]) == 2
    for item in todo["items"]:
        _ok(
            judge.post(
                "/api/judge/guesses",
                json={"pair_id": item["pair_id"], "label": item["label"], "guess": "unsure"},
            )
        )
    progress = _ok(admin.get("/api/admin/study/TRAINING/texts"))["judges"][0]
    assert (progress["completed"], progress["assigned"], progress["guesses"]) == (1, 1, 2)

    # 13. Export, download, open: their text and the judge's rating are in
    # it; no names are. The names key is a separate download.
    _ok(admin.post("/api/admin/study/TRAINING/export"))
    (listed,) = _ok(admin.get("/api/admin/study/TRAINING/exports"))["exports"]
    archive = admin.get(f"/api/admin/study/TRAINING/exports/{listed['name']}")
    assert archive.status_code == 200
    with tarfile.open(fileobj=io.BytesIO(archive.content)) as tar:
        everything = b"".join(
            tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()
        ).decode("utf-8", "replace")
        judging = json.load(
            tar.extractfile(
                next(m for m in tar.getmembers() if m.name.endswith("text_judging.json"))
            )
        )
    assert "Tides rise and fall." in everything
    assert "a practice justification" in json.dumps(judging)
    assert "Practice Person" not in everything and "Drop Out" not in everything
    key = _ok(admin.get(f"/api/admin/study/TRAINING/exports/{listed['name']}/pseudonyms"))
    assert key["participants"] == {"P01": "Practice Person", "P02": "Drop Out"}

    # 14. Back up; the System tab reads; the practice study is in Costs.
    assert _ok(admin.post("/api/admin/backup", json={}))["bases_failed"] == []
    system = _ok(admin.get("/api/admin/system"))
    assert system["backups_total"] >= 1 and system["schema_version"] >= 16
    studies = _ok(admin.get("/api/admin/costs"))["studies"]
    assert [s["study_id"] for s in studies] == ["TRAINING"]

    # 15. The interview transcript: upload with the box unticked, see when
    # the audio is due, confirm, download, remove — and find all of it in
    # the audit log under the participant's code.
    page = "This is a practice transcript and not an interview. " * 20
    base = "/api/admin/study/TRAINING/transcripts"
    listing = _ok(admin.get(base))
    assert listing["transcripts"] == [] and "audio recording" in listing["statement"]["text"]
    today = datetime.date.today()
    up = _ok(
        admin.post(
            base,
            json={
                "participant_id": person["id"],
                "interview_date": today.isoformat(),
                "content": page,
            },
        )
    )["transcript"]
    assert up["audio_deleted"] is False
    assert up["audio_due"] == (today + datetime.timedelta(days=3)).isoformat()
    confirmed = _ok(admin.post(f"{base}/{up['id']}/audio-deleted", json={"confirmed": True}))
    assert confirmed["transcript"]["audio_deleted_by"] == "Practice Admin"
    got = admin.get(f"{base}/{up['id']}")
    assert got.status_code == 200 and got.text == page
    assert "interview-TRAINING-P01-" in got.headers["content-disposition"]
    removed = _ok(
        admin.post(f"{base}/{up['id']}/remove", json={"reason": "It was a practice file."})
    )
    assert removed["transcript"]["removed"] is True
    trail = _ok(admin.get("/api/admin/audit-log?limit=500"))["entries"]
    mine = [e["action"] for e in reversed(trail) if e["subject"] == "interview transcript P01"]
    assert mine == ["upload", "transcript_downloaded", "upload_removed"]
    assert "Practice Person" not in json.dumps(trail)

    # 16. The model and the probe set: designate the application's model
    # and check it; upload the example probe set from the documentation;
    # the roster says block 1 has had no run; run it before block 1; the
    # run has its two rates and the roster turns.
    model_url = "/api/admin/study/TRAINING/model"
    probe_url = "/api/admin/study/TRAINING/probe"
    model = _ok(admin.get(model_url))
    assert model["state"] == "none" and model["configured"]
    assert _ok(admin.put(model_url, json={"model": model["configured"]}))["state"] == "unverified"
    assert _ok(admin.post(f"{model_url}/check"))["state"] == "active"
    example = os.path.join(os.path.dirname(__file__), "..", "docs", "probe-set-example.json")
    with open(example, encoding="utf-8") as f:
        probe = _ok(admin.post(f"{probe_url}/set", json={"content": f.read()}))
    assert (probe["set"]["items"], probe["set"]["controls"]) == (4, 2)

    def blocks():
        people = _ok(admin.get("/api/admin/study/TRAINING/participants"))["participants"]
        return [(p["block"], p["block_probe"]["done"]) for p in people]

    assert blocks() == [(1, False), (1, False)]
    started = _ok(admin.post(f"{probe_url}/runs", json={"purpose": "block", "block": 1}))
    assert started["run"]["status"] == "running"
    (run,) = _ok(admin.get(probe_url))["runs"]
    assert run["status"] == "completed" and run["items_ok"] == 4
    assert run["tension_rate"] is not None and run["spurious_rate"] is not None
    assert run["flagged"] is None and "0 of 3 runs" in run["flag_detail"]
    assert blocks() == [(1, True), (1, True)]
    items = _ok(admin.get(f"{probe_url}/runs/{run['id']}"))["results"]
    assert [i["item_key"] for i in items] == [
        "tides-seeded",
        "clouds-seeded",
        "tides-control",
        "clouds-control",
    ]
    purposes = {p["purpose"] for p in _ok(admin.get("/api/admin/costs"))["by_purpose"]}
    assert {"drift_probe", "model_check"} <= purposes

    # 17. Consent: upload the practice form from the documentation; the
    # people enrolled before it show as not given; a new person's page
    # has the form on it and no way to start a session until it is in;
    # the staff read the form and make the researcher's statement.
    consent_url = "/api/admin/study/TRAINING/consent"
    assert _ok(admin.get(consent_url))["form"] is None
    practice_form = os.path.join(
        os.path.dirname(__file__), "..", "docs", "consent-form-example.json"
    )
    with open(practice_form, encoding="utf-8") as f:
        info = _ok(admin.post(f"{consent_url}/form", json={"content": f.read()}))
    assert info["form"]["version"] == "practice-1"
    assert (info["form"]["statements"], info["form"]["required"]) == (6, 3)
    earlier = _ok(admin.get("/api/admin/study/TRAINING/participants"))["participants"]
    assert {p["consent"]["state"] for p in earlier} == {"none"}

    newcomer = _ok(
        admin.post(
            "/api/admin/study/TRAINING/participants", json={"display_name": "Consent Person"}
        )
    )
    assert newcomer["consent"]["state"] == "requested"
    visitor = TestClient(app)
    newcomer_link = f"/api/participant/{newcomer['page_token']}"
    opened_page = _ok(visitor.get(newcomer_link))
    page = opened_page["consent"]
    assert page["state"] == "open"
    assert [s["state"] for s in opened_page["sessions"]] == ["needs_consent", "needs_consent"]
    # (The session's own link, tried anyway, is held with a message.)
    held = visitor.post(f"/api/study/{newcomer['sessions'][0]['token']}")
    assert held.status_code == 409 and held.json()["detail"]["status"] == "consent_required"
    shown = [st for section in page["form"]["sections"] for st in section["statements"]]
    answers = {st["key"]: st["required"] or st["key"] == "open_publication" for st in shown}
    unsigned = visitor.post(
        f"{newcomer_link}/consent", json={"answers": answers, "typed_name": ""}
    )
    assert unsigned.status_code == 422
    after = _ok(
        visitor.post(
            f"{newcomer_link}/consent", json={"answers": answers, "typed_name": "Consent Person"}
        )
    )
    copy = after["consent"]
    assert copy["state"] == "given" and copy["typed_name"] == "Consent Person"
    assert after["sessions"][0]["state"] == "ready"
    todo = _ok(admin.get("/api/admin/study/TRAINING/participants"))["todo"]
    assert any("researcher's statement" in t["text"] and t["who"] == "you" for t in todo)

    record_url = f"/api/admin/study/TRAINING/participants/{newcomer['id']}/consent"
    read = _ok(admin.get(record_url))
    assert all(st["agreed"] for st in read["statements"] if st["required"])
    assert [st["agreed"] for st in read["statements"] if not st["required"]] == [
        True,
        False,
        False,
    ]
    made = _ok(admin.post(f"{record_url}/researcher-statement"))
    assert made["researcher"]["name"] == "Practice Admin"
    line = next(
        p["consent"]
        for p in _ok(admin.get("/api/admin/study/TRAINING/participants"))["participants"]
        if p["id"] == newcomer["id"]
    )
    assert line["state"] == "given" and line["choices"]["open_publication"] is True
    assert line["researcher"]["name"] == "Practice Admin"
    _ok(visitor.post(f"/api/study/{after['sessions'][0]['start']}"))

    # 18. The judges' consent form: uploaded with the same button; the
    # practice judge's queue asks for it before showing a pair again, and
    # opens when it is in. Nothing is sent to anyone.
    judges_form = os.path.join(
        os.path.dirname(__file__), "..", "docs", "judge-consent-form-example.json"
    )
    with open(judges_form, encoding="utf-8") as f:
        info = _ok(admin.post(f"{consent_url}/form", json={"content": f.read()}))
    assert info["judge_form"]["version"] == "practice-judges-1"
    assert info["form"]["version"] == "practice-1"  # the participants' form is untouched
    held_queue = _ok(judge.get("/api/judge/pairs"))
    assert held_queue["pairs"] == [] and held_queue["consent_outstanding"] == 1
    progress = _ok(admin.get("/api/admin/study/TRAINING/texts"))["judges"][0]
    assert progress["consent"]["state"] == "missing"
    todo = _ok(admin.get("/api/admin/study/TRAINING/participants"))["todo"]
    assert any(t["who"] == "judge" and "judges' consent form" in t["text"] for t in todo)
    (asked,) = _ok(judge.get("/api/judge/consent"))["outstanding"]
    judge_answers = {
        st["key"]: st["required"]
        for section in asked["form"]["sections"]
        for st in section["statements"]
    }
    done = _ok(
        judge.post(
            f"/api/judge/consent/{asked['form_id']}",
            json={"answers": judge_answers, "typed_name": "Practice Judge"},
        )
    )
    assert done["outstanding"] == [] and done["given"][0]["typed_name"] == "Practice Judge"
    assert len(_ok(judge.get("/api/judge/pairs"))["pairs"]) == 1
    progress = _ok(admin.get("/api/admin/study/TRAINING/texts"))["judges"][0]
    assert progress["consent"]["state"] == "given"
    assert progress["consent"]["choices"] == {"named_acknowledgement": False}

    # 19. A withdrawal: someone stops part-way, with their data kept —
    # their session closes and their page says so — and then (an admin)
    # their data is erased: the name goes, the log says what was removed,
    # and the archive from step 13, which held their data, is off the server.
    leaver = _ok(
        admin.post("/api/admin/study/TRAINING/participants", json={"display_name": "Leaver"})
    )
    leaver_link = f"/api/participant/{leaver['page_token']}"
    leaving = TestClient(app)
    ready = _ok(
        leaving.post(
            f"{leaver_link}/consent", json={"answers": answers, "typed_name": "Leaver Person"}
        )
    )
    _ok(leaving.post(f"/api/study/{ready['sessions'][0]['start']}"))
    _ok(leaving.post("/api/study/session/begin-tutorial"))
    withdraw_url = f"/api/admin/study/TRAINING/participants/{leaver['id']}/withdraw"
    kept = _ok(admin.post(withdraw_url, json={"data": "kept"}))["participant"]
    assert kept["withdrawn"]["data"] == "kept"
    assert kept["sessions"][0]["session_state"] == "interrupted"
    assert _ok(leaving.get(leaver_link))["withdrawn"] == {"data": "kept"}
    assert _ok(admin.get("/api/admin/study/TRAINING/exports"))["exports"]  # step 13's archive
    unconfirmed = admin.post(withdraw_url, json={"data": "erased", "confirm": "Leaver"})
    assert unconfirmed.status_code == 422
    erased = _ok(
        admin.post(withdraw_url, json={"data": "erased", "confirm": leaver["participant_code"]})
    )
    assert erased["participant"]["display_name"] == ""
    assert erased["participant"]["withdrawn"]["erased"]["session_databases"] >= 1
    assert _ok(admin.get("/api/admin/study/TRAINING/exports"))["exports"] == []
    assert erased["export_downloads"] and erased["backups_keep_the_promise"] is True
    log = _ok(admin.get("/api/admin/study/TRAINING/withdrawals"))["withdrawals"]
    assert [(w["participant_code"], w["data"]) for w in log] == [
        (leaver["participant_code"], "kept"),
        (leaver["participant_code"], "erased"),
    ]
    assert _ok(leaving.get(leaver_link))["withdrawn"] == {"data": "erased"}

    # 20. The coverage checklist is a step of its own, after the ratings:
    # uploaded, it changes nothing for the judge until the staff open the
    # pass; then each text has its own points, the ratings are locked, and
    # nothing more can be assigned.
    practice_checklist = os.path.join(
        os.path.dirname(__file__), "..", "docs", "coverage-checklist-example.json"
    )
    with open(practice_checklist, encoding="utf-8") as f:
        uploaded = _ok(
            admin.post("/api/admin/study/TRAINING/checklist", json={"content": f.read()})
        )
    assert uploaded["checklist"]["points"] == {"A": 3, "B": 3} and uploaded["pass"] is None
    waiting = _ok(judge.get("/api/judge/pairs"))["checklist"]
    assert waiting["waiting_for_staff"] is True and waiting["open"] is False
    assert "checklist" not in _ok(judge.get(f"/api/judge/pairs/{pair['pair_id']}"))["texts"]["A"]
    todo = _ok(admin.get("/api/admin/study/TRAINING/participants"))["todo"]
    assert any(t["who"] == "you" and "open the checklist pass" in t["text"] for t in todo)
    opened_pass = _ok(admin.post("/api/admin/study/TRAINING/checklist/open-pass"))
    assert opened_pass["pass"]["opened_by"] == "Practice Admin"
    step = _ok(judge.get("/api/judge/checklists"))
    assert (step["open"], step["required"], step["done"]) == (True, 2, 0)
    locked = judge.post(f"/api/judge/pairs/{pair['pair_id']}/rank", json={"preferred": "B"})
    assert locked.status_code == 409 and locked.json()["detail"]["status"] == "locked"
    for item in step["items"]:
        assert len(item["checklist"]["points"]) == 3 and item["content"]
        _ok(
            judge.post(
                "/api/judge/checklists",
                json={
                    "pair_id": item["pair_id"],
                    "label": item["label"],
                    "answers": {pt["key"]: 1 for pt in item["checklist"]["points"]},
                },
            )
        )
    progress = _ok(admin.get("/api/admin/study/TRAINING/texts"))["judges"][0]
    assert (progress["checklists"], progress["texts_rated"]) == (2, 2)
    too_late = admin.post(
        "/api/admin/study/TRAINING/text-assignments", json={"judge_actor_id": judge_id}
    )
    assert too_late.status_code == 409
    assert too_late.json()["detail"]["status"] == "checklist_pass_open"

    # 21. The participant's review and the open release. "Consent Person"
    # ticked open publication in step 17 and had started session 1: both
    # sessions are finished from their link, the review opens by itself,
    # they strike out a sentence and withhold a transcript on their own
    # page, and the admin's release holds exactly what they left.
    _ok(visitor.post("/api/study/session/begin-tutorial"))
    _ok(visitor.post("/api/study/session/begin-task"))
    _ok(
        visitor.post(
            "/api/study/session/finish",
            json={"content": "A first sentence to take out. And one to leave in."},
        )
    )
    for state in ("surveyed", "complete"):
        last_of_one = _ok(visitor.post("/api/study/session/advance", json={"to_state": state}))
    assert last_of_one["material_review"] is False  # a session is still to come
    second_link = _ok(visitor.get(newcomer_link))["sessions"][1]["start"]
    _ok(visitor.post(f"/api/study/{second_link}"))
    _ok(visitor.post("/api/study/session/begin-tutorial"))
    _ok(visitor.post("/api/study/session/begin-task"))
    draft = "Clouds are water. They form when air cools. They come in layers and heaps."
    _ok(visitor.put("/api/study/session/text", json={"content": draft}))
    _ok(visitor.post("/api/study/session/positum"))
    _ok(visitor.post("/api/study/session/finish", json={"content": draft}))
    for state in ("surveyed", "complete"):
        last_of_two = _ok(visitor.post("/api/study/session/advance", json={"to_state": state}))
    assert last_of_two["material_review"] is True  # the last screen says where it is
    assert _ok(visitor.get(newcomer_link))["material"]["state"] == "open"
    mine = _ok(visitor.get(f"{newcomer_link}/material"))
    keys = [item["key"] for item in mine["items"]]
    assert "s1.text" in keys and "s2.text" in keys and "s2.transcript" in keys
    saved = _ok(
        visitor.post(
            f"{newcomer_link}/material",
            json={"withheld": ["s2.transcript"], "removed": {"s1.text": [0]}},
        )
    )
    assert (saved["items_withheld"], saved["passages_removed"]) == (1, 1)
    row = next(
        p
        for p in _ok(admin.get("/api/admin/study/TRAINING/participants"))["participants"]
        if p["id"] == newcomer["id"]
    )
    assert row["release"]["state"] == "open"
    assert (row["release"]["items_withheld"], row["release"]["passages_removed"]) == (1, 1)
    before = _ok(admin.get("/api/admin/study/TRAINING/release"))
    assert before["material_released"] == []
    assert [p["participant_code"] for p in before["material_in_review"]] == [
        newcomer["participant_code"]
    ]
    _ok(
        visitor.post(
            f"{newcomer_link}/material",
            json={"withheld": ["s2.transcript"], "removed": {"s1.text": [0]}, "finished": True},
        )
    )
    release = _ok(admin.post("/api/admin/study/TRAINING/release"))
    assert release["material_released"] == [newcomer["participant_code"]]
    assert (release["items_withheld"], release["passages_removed"]) == (1, 1)
    got = admin.get(f"/api/admin/study/TRAINING/releases/{release['name']}")
    assert got.status_code == 200
    with tarfile.open(fileobj=io.BytesIO(got.content)) as tar:
        members = {m.name.split("/", 1)[1]: m for m in tar.getmembers() if m.isfile()}
        folder = f"material/{newcomer['participant_code']}"
        text_one = tar.extractfile(members[f"{folder}/session-1/text.txt"]).read().decode()
        everything = b"".join(tar.extractfile(m).read() for m in members.values()).decode()
    assert text_one == "[removed at the participant's request] And one to leave in."
    assert f"{folder}/session-2/text.txt" in members
    assert f"{folder}/session-2/transcript.json" not in members
    assert [m for m in members if m.startswith("material/")] and all(
        m.startswith(folder) for m in members if m.startswith("material/")
    )
    for name in ("Consent Person", "Practice Person", "Practice Admin", "Practice Judge"):
        assert name not in everything, name

    # 22. The protocol log: the sessions' deviations and the withdrawal are
    # already in it; a data request is added, and stays.
    log_url = "/api/admin/study/TRAINING/protocol-log"
    before_log = _ok(admin.get(log_url))["log"]
    assert {"session", "withdrawal"} <= {line["source"] for line in before_log}
    added = _ok(
        admin.post(
            log_url,
            json={
                "kind": "data_request",
                "participant_code": person["participant_code"],
                "note": "Asked for a copy of the data held about them; sent the same day.",
            },
        )
    )["log"]
    assert len(added) == len(before_log) + 1
    assert [line for line in added if line["source"] == "study"][0]["kind"] == "data_request"
