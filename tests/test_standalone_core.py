"""The dialectic does not need the study.

A dialectic outside a study and one in the study's Elenchus condition are
the same thing worked on in the same screen (tests/test_positum.py holds
the two to the same requests). The study is built on top: its sessions,
consent, questionnaires, judging and exports use the dialectic, and the
dialectic uses none of them. This runs one from first draft to PDF with
every study module made impossible to import.
"""

import os
import pathlib
import subprocess
import sys

import elenchus

# Everything that exists only because there is a study.
STUDY_MODULES = [
    "study_flow",
    "study_enrolment",
    "study_export",
    "study_log",
    "questionnaires",
    "text_judging",
    "coverage_checklist",
    "consent",
    "judge_consent",
    "participant_page",
    "material_review",
    "open_release",
    "withdrawal",
    "session_clock",
    "session_log",
    "interview_transcripts",
    "designated_model",
    "drift_probe",
    "integrity",
    "server",
]

RUN = """
import json, sys

BLOCKED = set(sys.argv[1].split(","))

class NoStudy:
    def find_spec(self, name, path=None, target=None):
        parts = name.split(".")
        if parts[0] == "elenchus" and len(parts) > 1 and parts[1] in BLOCKED:
            raise ImportError(f"the core asked for {name}")

sys.meta_path.insert(0, NoStudy())

from elenchus import study_text
from elenchus.dialectical_state import DialecticalState
from elenchus.llm_client import ChatCategory, ChatResult
from elenchus.opponent import Opponent
from elenchus.pdf_report import generate_pdf_report

class Scripted:
    model, answers = "stand-in", []

    def chat(self, messages, **kw):
        self.sent = messages
        acts, tensions = self.answers.pop(0)
        text = json.dumps({"speech_acts": acts, "new_tensions": tensions, "response": "Go on."})
        return ChatResult(category=ChatCategory.SUCCESS, text=text, attempts=1, latency_ms=1,
                          prompt_tokens=1, completion_tokens=1, model=self.model)

def written(kind, claim, **more):
    return {"type": kind, "proposition": claim, "source": "text", **more}

state = DialecticalState.create(":memory:", "Tides")
con = state.base.con
opponent = Opponent(api_key="none")
opponent._llm_client = llm = Scripted()
llm.answers = [
    ([written("COMMIT", "Tides follow the Moon"), written("COMMIT", "Lakes have no tides")],
     [{"gamma": ["Tides follow the Moon"], "delta": ["Lakes have tides"], "reason": "r"}]),
    ([written("RETRACT", "Lakes have no tides")], []),
]

FIRST, SECOND = "Tides follow the Moon. Lakes have none.", "Tides follow the Moon."
first = study_text.save_snapshot(con, FIRST, trigger="positum")
opponent.respond(FIRST, state, draft=FIRST, positum=True, draft_snapshot_id=first["id"])
state.accept_tension(1)
second = study_text.save_snapshot(con, SECOND, trigger="autosave")
opponent.respond("I've revised my text.", state, draft=SECOND, previous_draft=FIRST,
                 draft_snapshot_id=second["id"])
assert "PREVIOUS DRAFT" in llm.sent[-1]["content"]

s = state.to_dict()
assert s["commitments"] == ["Tides follow the Moon"], s["commitments"]
assert len(s["implications"]) == 1
assert study_text.last_read(con)["content"] == SECOND
assert generate_pdf_report(state, "Summary.")[:4] == b"%PDF"
print("done")
"""


def test_a_dialectic_with_its_text_runs_without_the_study():
    source = pathlib.Path(elenchus.__file__).parent
    missing = [m for m in STUDY_MODULES if not (source / f"{m}.py").exists()]
    assert not missing, "renamed? the test would block nothing"
    env = {k: v for k, v in os.environ.items() if k != "ELENCHUS_PROMPT_DIR"}
    r = subprocess.run(
        [sys.executable, "-c", RUN, ",".join(STUDY_MODULES)],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert r.returncode == 0 and r.stdout.strip() == "done", r.stderr[-2000:]
