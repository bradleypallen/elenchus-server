"""
answer_format.py — the shape every Elenchus-condition opponent answer
must have, sent to the provider so the model cannot answer in any other.

The opponent's prompt asks for a JSON object of speech acts, tensions and
the prose the respondent reads. Asking is not enough: until 0.29.0 the
model answered in prose only on about two turns in five in the first
dozen of a session, and such a turn records no claims and no tensions and
shows the respondent none — the Elenchus treatment, silently missing.
With Anthropic's structured outputs (`output_config.format`) the model's
output is constrained to this schema as it is generated, so a prose-only
answer cannot be produced. The prompt is unchanged: it still describes
the same object, field by field.

Where it applies (`Opponent._answer_format`): the Elenchus opponent's
turns — a participant's, and the probe set's, which must be asked the
same way — on the Anthropic protocol, with the Phase B speech acts off
(the study's setting; Phase B's acts are not in this schema). Not the
baseline assistant (prose by design), not the report summary, not the
model check. An OpenAI-compatible provider is not sent it (support
varies by provider); its turns are recorded as unconstrained, and
`reply_structure.py` still counts any prose-only answer.

**This is model input in a study**, like the prompt: a change to the
schema is the PI's decision, takes a new `VERSION` (`opponent/YYYY-MM-DD`),
the pins in `tests/test_answer_format.py`, the table in
`docs/prompts.md` and the changelog — together. Every turn records the
label it was constrained by (`turn_log.output_schema`, base migration
0009; NULL = none sent), and the export manifest carries label and hash.

The schema follows the API's rules: every object closed
(`additionalProperties: false`), no numeric or string-length limits, no
recursion. Fields the prompt describes as optional are optional here.
"""

from __future__ import annotations

import hashlib
import json

VERSION = "opponent/2026-12-13"

SPEECH_ACT_TYPES = (
    "COMMIT",
    "DENY",
    "ACCEPT_TENSION",
    "CONTEST_TENSION",
    "RETRACT",
    "REFINE",
)


def _nullable(schema: dict) -> dict:
    return {"anyOf": [schema, {"type": "null"}]}


SCHEMA: dict = {
    "type": "object",
    "properties": {
        "speech_acts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": list(SPEECH_ACT_TYPES)},
                    "proposition": _nullable({"type": "string"}),
                    "target_tension_id": _nullable({"type": "integer"}),
                    "old_proposition": _nullable({"type": "string"}),
                    "source": _nullable({"type": "string", "enum": ["text"]}),
                },
                "required": ["type"],
                "additionalProperties": False,
            },
        },
        "new_tensions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "gamma": {"type": "array", "items": {"type": "string"}},
                    "delta": {"type": "array", "items": {"type": "string"}},
                    "reason": {"type": "string"},
                },
                "required": ["gamma", "delta", "reason"],
                "additionalProperties": False,
            },
        },
        "response": {"type": "string"},
    },
    "required": ["speech_acts", "new_tensions", "response"],
    "additionalProperties": False,
}


def canonical() -> str:
    """The schema as one canonical JSON text — what the hash is of."""
    return json.dumps(SCHEMA, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256() -> str:
    return hashlib.sha256(canonical().encode("utf-8")).hexdigest()


def identity() -> dict:
    """Label and hash, for the export manifest and the System tab."""
    return {"label": VERSION, "sha256": sha256()}
