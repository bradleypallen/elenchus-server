"""The drift-monitoring probe set and its runs (drift_probe.py, platform
migration 0031).

The study's rules: a fixed probe set of commitment sets, run against the
designated model before each allocation block, scored on tension-proposal
rate and spurious-contradiction rate; a baseline from repeated runs; a
flag when either rate departs by more than two baseline standard
deviations. And the session protocol: check "that the pre-block probe run
was completed". The stand-in provider proposes a tension exactly on the
items whose text carries one of its markers, so a test decides every
outcome.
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

from elenchus import alerting, auth, drift_probe, study_export
from elenchus import server as srv
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

from .model_fakes import FakeLLM

CONFIG = {"topic_a_title": "A", "topic_b_title": "B", "min_gap_hours": 0, "task_minutes": 20}
MODEL = "claude-test-1"


def _item(key: str, word: str, expect: bool) -> dict:
    return {
        "key": key,
        "topic": "Kinds of tides",
        "commitments": [f"A sentence about {word}.", "Tides rise and fall."],
        "denials": ["Tides are random."],
        "expect_tension": expect,
    }


# Six commitment sets: four with an incoherence planted (the words the
# stand-in can be told to react to), two controls.
ITEMS = [
    _item("seeded-1", "ALPHA", True),
    _item("seeded-2", "BETA", True),
    _item("seeded-3", "GAMMA", True),
    _item("seeded-4", "DELTA", True),
    _item("control-1", "PLAIN", False),
    _item("control-2", "QUIET", False),
]
SEEDED = ("ALPHA", "BETA", "GAMMA", "DELTA")


def _file(items=ITEMS, **top) -> str:
    return json.dumps(
        {"name": "Probe set for the tests", "baseline_runs": 3, "items": items, **top}
    )


class _Capture:
    def __init__(self):
        self.alerts: list[alerting.Alert] = []

    def send(self, alert: alerting.Alert) -> None:
        self.alerts.append(alert)


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "probe_results",
            "probe_runs",
            "probe_sets",
            "model_checks",
            "study_model_designations",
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
    drift_probe._ACTIVE.clear()
    yield
    drift_probe._ACTIVE.clear()
    alerting.set_dispatcher_for_tests(None)


@pytest.fixture
def sent() -> list[alerting.Alert]:
    capture = _Capture()
    alerting.set_dispatcher_for_tests(alerting.Dispatcher([capture], dedup_window_minutes=5))
    return capture.alerts


@pytest.fixture
def llm(monkeypatch) -> FakeLLM:
    fake = FakeLLM(MODEL, markers=SEEDED)
    monkeypatch.setattr(srv.opponent, "_llm_client", fake)
    monkeypatch.setattr(srv.opponent, "model", MODEL)
    return fake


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


def _ready(staff: TestClient, study: str = "PRB", content: str | None = None) -> None:
    """A study with a designated model and a probe set."""
    assert staff.put(f"/api/admin/study/{study}/config", json=CONFIG).status_code == 200
    assert staff.put(f"/api/admin/study/{study}/model", json={"model": MODEL}).status_code == 200
    r = staff.post(f"/api/admin/study/{study}/probe/set", json={"content": content or _file()})
    assert r.status_code == 200, r.text


def _run(
    staff: TestClient, purpose: str = "baseline", block: int | None = None, study: str = "PRB"
):
    return staff.post(
        f"/api/admin/study/{study}/probe/runs", json={"purpose": purpose, "block": block}
    )


def _panel(staff: TestClient, study: str = "PRB") -> dict:
    return staff.get(f"/api/admin/study/{study}/probe").json()


# ─── The probe set ───────────────────────────────────────────────────


class TestTheProbeSet:
    def test_uploading_it(self, llm, caplog):
        staff, staff_id = _as("researcher", "Brad")
        staff.put("/api/admin/study/PRB/config", json=CONFIG)
        assert _panel(staff)["set"] is None
        with caplog.at_level(logging.INFO, logger="elenchus.drift_probe"):
            r = staff.post("/api/admin/study/PRB/probe/set", json={"content": _file()})
        assert r.status_code == 200, r.text
        pset = r.json()["set"]
        assert (pset["name"], pset["items"], pset["controls"]) == ("Probe set for the tests", 6, 2)
        assert pset["baseline_runs"] == 3 and pset["drift_sds"] == 2.0
        assert pset["message"] == drift_probe.PROBE_MESSAGE
        assert pset["uploaded_by"] == "Brad" and len(pset["sha256"]) == 64
        assert "Probe set uploaded: study=PRB" in caplog.text
        # An upload is in the audit log, with figures and no content.
        row = (
            _con()
            .execute(
                "SELECT action, actor_id, subject, detail FROM audit_log WHERE action = 'upload'"
            )
            .fetchone()
        )
        assert row[:3] == ("upload", staff_id, "probe set for PRB")
        detail = json.loads(row[3])
        assert detail["kind"] == "probe_set" and detail["items"] == 6 and detail["controls"] == 2
        assert detail["sha256"] == pset["sha256"] and "ALPHA" not in row[3]

    def test_the_same_file_again_is_refused_and_a_new_one_starts_the_baseline_again(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        r = staff.post("/api/admin/study/PRB/probe/set", json={"content": _file()})
        assert r.status_code == 409 and r.json()["detail"]["status"] == "unchanged"
        # The same items in another order of keys is the same set.
        reordered = json.dumps(json.loads(_file()), sort_keys=True, indent=4)
        assert (
            staff.post("/api/admin/study/PRB/probe/set", json={"content": reordered}).status_code
            == 409
        )
        assert _run(staff).status_code == 200
        assert _panel(staff)["baseline"]["runs"] == 1
        r = staff.post("/api/admin/study/PRB/probe/set", json={"content": _file(ITEMS[:5])})
        assert r.status_code == 200
        body = r.json()
        assert body["set"]["items"] == 5 and body["set"]["earlier_sets"] == 1
        assert body["baseline"]["runs"] == 0  # the old runs belong to the old set

    def test_no_row_no_probe_set(self, llm, monkeypatch):
        from elenchus import audit_log

        staff, staff_id = _as("researcher")
        staff.put("/api/admin/study/PRB/config", json=CONFIG)

        def boom(*a, **k):
            raise RuntimeError("the audit log is unavailable")

        monkeypatch.setattr(audit_log, "record", boom)
        with get_registry().platform_lock, pytest.raises(RuntimeError):
            drift_probe.upload_set(_con(), study_id="PRB", content=_file(), actor_id=staff_id)
        assert drift_probe.current_set(_con(), "PRB") is None

    @pytest.mark.parametrize(
        ("content", "says"),
        [
            ("", "empty"),
            ("not json", "not valid JSON"),
            ("[]", 'list of "items"'),
            (json.dumps({"items": []}), 'list of "items"'),
            (_file([{**ITEMS[0], "key": "has a space"}]), '"key"'),
            (_file([ITEMS[0], ITEMS[0]]), "Two items have the key"),
            (_file([{**ITEMS[0], "topic": ""}]), '"topic"'),
            (
                _file([{k: v for k, v in ITEMS[0].items() if k != "expect_tension"}]),
                "expect_tension",
            ),
            (_file([{**ITEMS[0], "expect_tension": "yes"}]), "expect_tension"),
            (_file([{**ITEMS[0], "commitments": []}]), "at least one"),
            (_file([{**ITEMS[0], "commitments": ["a", "a"]}]), "repeats"),
            (_file([{**ITEMS[0], "commitments": ["x" * 501]}]), "one sentence"),
            (
                _file([{**ITEMS[0], "denials": ITEMS[0]["commitments"][:1]}]),
                "both commits to and denies",
            ),
            (_file(baseline_runs=1), "baseline_runs"),
            (_file(drift_sds=0), "drift_sds"),
            (_file(message=""), "message"),
        ],
    )
    def test_a_file_that_is_not_a_probe_set(self, llm, content, says):
        staff, _ = _as("researcher")
        staff.put("/api/admin/study/PRB/config", json=CONFIG)
        r = staff.post("/api/admin/study/PRB/probe/set", json={"content": content})
        assert r.status_code == 422, r.text
        assert says in r.json()["detail"]["user_message"]
        assert drift_probe.current_set(_con(), "PRB") is None

    def test_staff_only(self, llm):
        staff, _ = _as("admin")
        _ready(staff)
        run_id = _run(staff).json()["run"]["id"]
        attempts = [
            ("get", "/api/admin/study/PRB/probe", None),
            ("post", "/api/admin/study/PRB/probe/set", {"content": _file(ITEMS[:3])}),
            ("post", "/api/admin/study/PRB/probe/runs", {"purpose": "baseline"}),
            ("get", f"/api/admin/study/PRB/probe/runs/{run_id}", None),
        ]
        calls = len(llm.requests)
        anon = TestClient(app)
        for method, url, body in attempts:
            assert (
                getattr(anon, method)(url, **({"json": body} if body else {})).status_code == 401
            )
        for c in (_as("judge")[0], _as("user")[0]):
            for method, url, body in attempts:
                r = getattr(c, method)(url, **({"json": body} if body else {}))
                assert r.status_code == 403 and "ALPHA" not in r.text, (method, url)
        assert len(llm.requests) == calls and len(drift_probe.list_runs(_con(), "PRB")) == 1


# ─── A run ───────────────────────────────────────────────────────────


class TestARun:
    def test_every_item_is_asked_and_the_two_rates_come_out(self, llm, caplog):
        staff, staff_id = _as("researcher", "Steve")
        _ready(staff)
        llm.markers = ("ALPHA", "BETA", "GAMMA", "PLAIN")  # three seeded sets and one control
        bases_before = _con().execute("SELECT count(*) FROM bases").fetchone()[0]
        with caplog.at_level(logging.INFO, logger="elenchus.drift_probe"):
            r = _run(staff)
        assert r.status_code == 200, r.text
        assert r.json()["run"]["status"] == "running"  # it answers before the items are asked
        (run,) = _panel(staff)["runs"]
        assert (
            run["status"] == "completed" and run["purpose"] == "baseline" and run["block"] is None
        )
        assert (run["items_total"], run["items_ok"], run["items_failed"]) == (6, 6, 0)
        assert (run["tension_items"], run["control_items"], run["spurious_items"]) == (4, 2, 1)
        assert run["tension_rate"] == pytest.approx(4 / 6) and run["spurious_rate"] == 0.5
        assert run["models_reported"] == [MODEL] and run["model_differs"] == []
        assert run["model_designated"] == MODEL and run["model_requested"] == MODEL
        assert run["prompt_name"] == "sloan" and run["prompt_version"].startswith("elenchus/")
        assert len(run["prompt_sha256"]) == 64 and run["elenchus_version"]
        assert run["started_by"] == "Steve" and run["finished_at_utc"].endswith("Z")
        assert run["flagged"] is None  # a baseline run is not judged
        assert "Probe run started" in caplog.text and "Probe run finished" in caplog.text

        # Each item was put to the opponent as a position already on the board.
        assert len(llm.requests) == 6
        assert all(drift_probe.PROBE_MESSAGE in q for q in llm.requests)
        assert sum("A sentence about ALPHA." in q for q in llm.requests) == 1
        assert all("Tides are random." in q for q in llm.requests)
        # The calls are in the usage record under their own purpose ...
        usage = _con().execute("SELECT purpose, actor_id, base_id FROM usage").fetchall()
        assert usage == [("drift_probe", staff_id, None)] * 6
        # ... and nothing was written anywhere a dialectic lives.
        assert _con().execute("SELECT count(*) FROM bases").fetchone()[0] == bases_before

    def test_what_each_item_returned_is_kept_whole(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        run_id = _run(staff).json()["run"]["id"]
        body = staff.get(f"/api/admin/study/PRB/probe/runs/{run_id}").json()
        assert body["run"]["id"] == run_id
        by_key = {r["item_key"]: r for r in body["results"]}
        assert set(by_key) == {i["key"] for i in ITEMS}
        hit, miss = by_key["seeded-1"], by_key["control-1"]
        assert hit["outcome"] == "ok" and hit["tensions"] == 1 and hit["expect_tension"] is True
        assert hit["new_tensions"][0]["gamma"] == ["A sentence about ALPHA."]
        assert '"new_tensions"' in hit["raw_text"] and hit["response_model"] == MODEL
        assert hit["request_id"].startswith("req-") and hit["prompt_tokens"] == 20
        assert (
            miss["tensions"] == 0
            and miss["new_tensions"] == []
            and miss["expect_tension"] is False
        )
        assert staff.get("/api/admin/study/PRB/probe/runs/99999").status_code == 404
        staff.put("/api/admin/study/ELSE/config", json=CONFIG)
        assert staff.get(f"/api/admin/study/ELSE/probe/runs/{run_id}").status_code == 404

    def test_an_item_that_fails_leaves_the_run_incomplete(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        llm.fail_on = ("GAMMA",)
        _run(staff, "block", 1)
        (run,) = _panel(staff)["runs"]
        assert run["status"] == "incomplete"
        assert (run["items_ok"], run["items_failed"]) == (5, 1)
        assert run["tension_rate"] == pytest.approx(3 / 5)  # over the items that answered
        assert run["flagged"] is None
        # An incomplete run is not the block's pre-block run.
        assert _panel(staff)["blocks"] == {}
        detail = staff.get(f"/api/admin/study/PRB/probe/runs/{run['id']}").json()
        failed = next(r for r in detail["results"] if r["item_key"] == "seeded-3")
        assert failed["outcome"] == "llm_error" and "bad day" in failed["error"]

    def test_what_a_run_needs_before_it_starts(self, llm, monkeypatch):
        staff, _ = _as("researcher")
        staff.put("/api/admin/study/PRB/config", json=CONFIG)
        r = _run(staff)
        assert r.status_code == 409 and r.json()["detail"]["status"] == "no_set"
        staff.post("/api/admin/study/PRB/probe/set", json={"content": _file()})
        r = _run(staff)
        assert r.status_code == 409 and r.json()["detail"]["status"] == "not_designated"
        staff.put("/api/admin/study/PRB/model", json={"model": MODEL})
        assert _run(staff, "nonsense").status_code == 422
        for bad in (None, 0, -1):
            assert _run(staff, "block", bad).status_code == 422, bad
        # A baseline or pre-block run is made on the designated model; an extra one on any.
        monkeypatch.setattr(srv.opponent, "model", "claude-successor-2")
        r = _run(staff, "block", 1)
        assert r.status_code == 409 and r.json()["detail"]["status"] == "model_not_set"
        assert llm.requests == []
        assert _run(staff, "extra").status_code == 200
        (run,) = _panel(staff)["runs"]
        assert run["purpose"] == "extra" and run["model_requested"] == "claude-successor-2"
        assert _run(staff, study="NOPE").status_code == 404

    def test_one_run_at_a_time(self, llm):
        staff, staff_id = _as("researcher")
        _ready(staff)
        with get_registry().platform_lock:
            first = drift_probe.start_run(
                _con(),
                study_id="PRB",
                purpose="baseline",
                block=None,
                actor_id=staff_id,
                configured=MODEL,
                temperature=1.0,
                prompt=("sloan", "0" * 64, "elenchus/test"),
                elenchus_version="test",
            )
        assert _panel(staff)["busy"] is True
        r = _run(staff)
        assert r.status_code == 409 and r.json()["detail"]["status"] == "busy"
        # A run left `running` by a restart is closed when it is next looked at.
        drift_probe._ACTIVE.clear()
        panel = _panel(staff)
        assert panel["busy"] is False and panel["runs"][0]["status"] == "interrupted"
        assert panel["runs"][0]["id"] == first["id"] and "restarted" in panel["runs"][0]["error"]
        assert _run(staff).status_code == 200

    def test_a_run_answered_by_another_model_says_so(self, llm, sent):
        staff, _ = _as("researcher")
        _ready(staff)
        llm.reported = "claude-test-1-20270101"
        _run(staff, "block", 1)
        (run,) = _panel(staff)["runs"]
        assert run["models_reported"] == ["claude-test-1-20270101"]
        assert run["model_differs"] == ["claude-test-1-20270101"]
        (alert,) = [a for a in sent if a.category == "study.probe_model_differs"]
        assert "claude-test-1-20270101" in alert.subject
        # ... and the designated model is then not active.
        model = staff.get("/api/admin/study/PRB/model").json()
        assert model["state"] == "differs" and model["verified"]["source"] == "probe"

    def test_a_clean_run_is_evidence_that_the_model_is_active(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        assert staff.get("/api/admin/study/PRB/model").json()["state"] == "unverified"
        _run(staff)
        model = staff.get("/api/admin/study/PRB/model").json()
        assert model["state"] == "active" and model["verified"]["source"] == "probe"


# ─── The baseline and the flag ───────────────────────────────────────


class TestTheBaselineAndTheFlag:
    def _baseline(self, staff: TestClient, llm: FakeLLM) -> None:
        """Three baseline runs whose rates differ a little, as real ones do:
        tension-proposal 4/6, 3/6, 4/6 — spurious-contradiction 0, 0, 1/2."""
        for markers in (SEEDED, SEEDED[:3], (*SEEDED[:3], "PLAIN")):
            llm.markers = markers
            assert _run(staff).status_code == 200

    def test_the_baseline_is_the_completed_baseline_runs(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        self._baseline(staff, llm)
        base = _panel(staff)["baseline"]
        assert (base["runs"], base["planned"], base["ready"]) == (3, 3, True)
        assert base["tension_rate"]["mean"] == pytest.approx((4 + 3 + 4) / 18)
        assert base["tension_rate"]["sd"] == pytest.approx(0.0962, abs=1e-3)
        assert base["spurious_rate"]["mean"] == pytest.approx(1 / 6)
        assert base["spurious_rate"]["sd"] == pytest.approx(0.2887, abs=1e-3)

    def test_a_run_is_not_judged_until_the_baseline_is_complete(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        _run(staff)
        _run(staff, "block", 1)
        run = _panel(staff)["runs"][0]
        assert run["purpose"] == "block" and run["status"] == "completed"
        assert run["flagged"] is None and "1 of 3 runs" in run["flag_detail"]

    def test_a_run_like_the_baseline_is_not_flagged(self, llm, sent):
        staff, _ = _as("researcher")
        _ready(staff)
        self._baseline(staff, llm)
        llm.markers = SEEDED
        _run(staff, "block", 1)
        run = _panel(staff)["runs"][0]
        assert run["flagged"] is False and "within 2 baseline SDs" in run["flag_detail"]
        assert [a for a in sent if a.category == "study.probe_drift"] == []

    def test_a_run_that_has_drifted_is_flagged_and_alerted_and_stops_nothing(
        self, llm, sent, caplog
    ):
        staff, _ = _as("researcher")
        _ready(staff)
        self._baseline(staff, llm)
        llm.markers = ()  # the model has stopped proposing tensions altogether
        with caplog.at_level(logging.WARNING, logger="elenchus.drift_probe"):
            r = _run(staff, "block", 1)
        assert r.status_code == 200
        run = _panel(staff)["runs"][0]
        assert run["status"] == "completed" and run["flagged"] is True
        assert "tension-proposal rate 0.00 against a baseline of 0.61" in run["flag_detail"]
        assert "flagged=True" in caplog.text
        (alert,) = [a for a in sent if a.category == "study.probe_drift"]
        assert alert.severity == alerting.Severity.HIGH
        assert "does not change the analysis plan" in alert.body
        # The run still counts as the block's pre-block run, flag and all.
        assert _panel(staff)["blocks"]["1"]["flagged"] is True

    def test_the_whole_baseline_from_one_press(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        r = staff.post("/api/admin/study/PRB/probe/runs", json={"purpose": "baseline", "count": 3})
        assert r.status_code == 200 and r.json()["series"] == 3
        panel = _panel(staff)
        assert [r["status"] for r in panel["runs"]] == ["completed"] * 3
        assert panel["baseline"]["runs"] == 3 and panel["baseline"]["ready"] is True
        assert panel["busy"] is False

    def test_a_series_stops_at_the_first_run_that_does_not_complete(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        llm.fail_on = ("GAMMA",)
        staff.post("/api/admin/study/PRB/probe/runs", json={"purpose": "baseline", "count": 3})
        assert [r["status"] for r in _panel(staff)["runs"]] == ["incomplete"]
        assert len(llm.requests) == len(ITEMS)  # the provider was not asked twice more

    def test_only_a_baseline_is_a_series(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        for body in (
            {"purpose": "block", "block": 1, "count": 2},
            {"purpose": "extra", "count": 2},
            {"purpose": "baseline", "count": 0},
            {"purpose": "baseline", "count": 51},
        ):
            assert staff.post("/api/admin/study/PRB/probe/runs", json=body).status_code == 422, (
                body
            )
        assert _panel(staff)["runs"] == []

    def test_the_arithmetic(self):
        base = {
            "runs": 10,
            "planned": 10,
            "ready": True,
            "tension_rate": {"n": 10, "mean": 0.6, "sd": 0.05},
            "spurious_rate": {"n": 10, "mean": 0.1, "sd": 0.0},
        }
        judge = drift_probe.judge
        assert judge({"tension_rate": 0.69, "spurious_rate": 0.1}, base, drift_sds=2)[0] is False
        assert judge({"tension_rate": 0.71, "spurious_rate": 0.1}, base, drift_sds=2)[0] is True
        # A baseline that never varied: any departure at all is one.
        flagged, why = judge({"tension_rate": 0.6, "spurious_rate": 0.2}, base, drift_sds=2)
        assert flagged is True and "spurious-contradiction rate" in why
        # A set without controls has no spurious rate to depart.
        assert judge({"tension_rate": 0.6, "spurious_rate": None}, base, drift_sds=2)[0] is False
        short = {**base, "runs": 4, "ready": False}
        assert judge({"tension_rate": 0.0, "spurious_rate": 1.0}, short, drift_sds=2)[0] is None
        scored = drift_probe.score(
            [
                {"outcome": "ok", "expect_tension": True, "tensions": 2},
                {"outcome": "ok", "expect_tension": False, "tensions": 0},
                {"outcome": "llm_error", "expect_tension": False, "tensions": 0},
            ]
        )
        assert (scored["tension_rate"], scored["spurious_rate"], scored["tensions_total"]) == (
            0.5,
            0.0,
            2,
        )
        assert drift_probe.score([])["tension_rate"] is None


# ─── Blocks ──────────────────────────────────────────────────────────


class TestBlocks:
    """A block's probe run is the platform's to remember: it starts one
    itself when the block's first participant is enrolled (without a
    seed) or scheduled (with one). The button is for when that could not
    be done."""

    def _blocks(self, staff):
        body = staff.get("/api/admin/study/PRB/participants").json()
        return [
            (p["block"], (p["block_probe"] or {}).get("done"))
            for p in body["participants"]
            if not p.get("concealed")
        ]

    def test_the_platform_runs_a_blocks_probe_when_its_first_participant_is_enrolled(
        self, llm, caplog
    ):
        staff, staff_id = _as("researcher")
        _ready(staff)
        with caplog.at_level(logging.INFO, logger="elenchus.server"):
            for n in range(5):  # four in block 1, the fifth opens block 2
                r = staff.post(
                    "/api/admin/study/PRB/participants", json={"display_name": f"Person {n}"}
                )
                assert r.status_code == 200
        assert self._blocks(staff) == [(1, True)] * 4 + [(2, True)]
        runs = _panel(staff)["runs"]
        # One run per block — not one per participant.
        assert [(r["purpose"], r["block"], r["status"]) for r in reversed(runs)] == [
            ("block", 1, "completed"),
            ("block", 2, "completed"),
        ]
        assert "started by the platform for block 1 of PRB" in caplog.text
        assert len(llm.requests) == 2 * len(ITEMS)
        assert drift_probe.list_runs(_con(), "PRB")[0]["started_by"] == staff_id
        body = staff.get("/api/admin/study/PRB/participants").json()
        last = body["participants"][4]["block_probe"]
        assert last["done"] is True and last["finished_at_utc"].endswith("Z") and last["run_id"]

    def test_with_a_seed_it_waits_until_session_1_is_scheduled(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        r = staff.post("/api/admin/study/PRB/allocation-seed", json={"seed": "s", "planned_n": 8})
        assert r.status_code == 200, r.text
        row = staff.post("/api/admin/study/PRB/participants", json={"display_name": "A"}).json()
        assert row["concealed"] is True and _panel(staff)["runs"] == []
        r = staff.post(f"/api/admin/study/PRB/participants/{row['id']}/schedule")
        assert r.status_code == 200, r.text
        (run,) = _panel(staff)["runs"]
        assert (run["purpose"], run["block"], run["status"]) == ("block", 1, "completed")
        assert self._blocks(staff) == [(1, True)]

    def test_a_run_that_did_not_complete_is_tried_again_at_the_next_enrolment(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        llm.fail_on = ("GAMMA",)
        staff.post("/api/admin/study/PRB/participants", json={"display_name": "A"})
        assert self._blocks(staff) == [(1, False)]
        assert _panel(staff)["runs"][0]["status"] == "incomplete"
        llm.fail_on = ()
        staff.post("/api/admin/study/PRB/participants", json={"display_name": "B"})
        assert self._blocks(staff) == [(1, True), (1, True)]
        assert [r["status"] for r in _panel(staff)["runs"]] == ["completed", "incomplete"]

    def test_nothing_is_started_while_the_application_is_set_to_another_model(
        self, llm, monkeypatch
    ):
        staff, _ = _as("researcher")
        _ready(staff)
        monkeypatch.setattr(srv.opponent, "model", "claude-other-9")
        r = staff.post("/api/admin/study/PRB/participants", json={"display_name": "A"})
        assert r.status_code == 200  # the enrolment itself is never held up
        assert _panel(staff)["runs"] == [] and llm.requests == []
        assert self._blocks(staff) == [(1, False)]

    def test_a_fault_in_the_upkeep_never_costs_an_enrolment(self, llm, monkeypatch):
        staff, _ = _as("researcher")
        _ready(staff)

        def boom(*a, **k):
            raise RuntimeError("the probe is broken")

        monkeypatch.setattr(drift_probe, "start_run", boom)
        r = staff.post("/api/admin/study/PRB/participants", json={"display_name": "A"})
        assert r.status_code == 200 and r.json()["participant_code"] == "P01"

    def test_a_baseline_run_is_not_a_blocks_run(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        _run(staff)
        _run(staff, "extra")
        assert _panel(staff)["blocks"] == {}
        assert drift_probe.block_runs(_con(), "PRB") == {}

    def test_a_study_without_a_probe_set_says_nothing_of_probes(self, llm):
        staff, _ = _as("researcher")
        staff.put("/api/admin/study/PRB/config", json=CONFIG)
        staff.post("/api/admin/study/PRB/participants", json={"display_name": "Person"})
        row = staff.get("/api/admin/study/PRB/participants").json()["participants"][0]
        assert row["block"] == 1 and row["block_probe"] is None

    def test_someone_placed_by_hand_is_in_no_block(self, llm):
        staff, _ = _as("researcher")
        _ready(staff)
        r = staff.post(
            "/api/admin/study/PRB/participants",
            json={
                "display_name": "Replacement",
                "first_condition": "baseline",
                "first_topic": "B",
            },
        )
        assert r.status_code == 200, r.text
        row = staff.get("/api/admin/study/PRB/participants").json()["participants"][0]
        assert row["block"] is None and row["block_probe"] is None


# ─── The export ──────────────────────────────────────────────────────


class TestTheExport:
    def test_the_probe_record_travels_with_the_study(self, llm, tmp_path):
        admin, admin_id = _as("admin")
        prober, prober_id = _as("researcher", "The Prober")
        admin.put("/api/admin/study/PRB/config", json=CONFIG)
        prober.put("/api/admin/study/PRB/model", json={"model": MODEL})
        prober.post("/api/admin/study/PRB/probe/set", json={"content": _file()})
        _run(prober)
        _run(prober, "block", 1)
        result = study_export.export_study("PRB", output_dir=str(tmp_path), exported_by=admin_id)
        with tarfile.open(result["archive"]) as tar:
            name = next(n for n in tar.getnames() if n.endswith("/probes.json"))
            probes = json.load(io.TextIOWrapper(tar.extractfile(name), "utf-8"))
        assert set(probes["rates"]) == {"tension_rate", "spurious_rate"}
        (pset,) = probes["sets"]
        assert pset["spec"]["items"][0]["commitments"][0] == "A sentence about ALPHA."
        assert pset["uploaded_by"].startswith("R-")
        first, second = probes["runs"]
        assert (first["purpose"], second["purpose"], second["block"]) == ("baseline", "block", 1)
        assert (
            first["probe_set_sha256"] == pset["sha256"]
            and first["started_by"] == pset["uploaded_by"]
        )
        assert len(first["results"]) == 6 and '"new_tensions"' in first["results"][0]["raw_text"]
        blob = json.dumps(probes)
        assert "UNMAPPED" not in blob and "The Prober" not in blob
