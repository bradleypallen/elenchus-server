"""
reply_structure.py — whether the Elenchus opponent's replies came back
structured, as a number the staff can see while a study runs.

Every opponent turn should come back as a structured answer — speech
acts, tensions, and the prose the respondent reads. The base's turn log
records how each reply was read (`turn_log.parse_strategy`):

  * `direct` — the structured answer as asked (a fenced block included);
  * `brace_walk`, `json_repair…` — the structure found inside
    surrounding text, or mended: recovered, and recorded;
  * `plain_text_fallback` — **prose only**: the turn records no claims
    and no tensions, and the respondent is shown no tension to accept or
    contest. On that turn the treatment the study tests is not delivered.

Prose-only turns were the norm at the third and fourth turns until
0.29.0, when the opponent began to be sent its own earlier replies as it
wrote them. This module is how anyone would notice if they came back:

  * `summary(base_con)` — the counts for one dialectic, for the integrity
    report (and so `integrity.json` in the study export);
  * `note(...)` — called by the message route after an opponent turn,
    writes one platform row for a prose-only turn (platform migration
    0040), so the roster — which reads only the platform database — can
    show it on the session's row and in the to-do list;
  * `for_session(con, session_id, base_id)` — the turn numbers the roster
    shows.

`note` never raises: a fault here must not cost a participant their turn.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

logger = logging.getLogger(__name__)

PROSE_ONLY = "plain_text_fallback"
# Read as asked (`response_parsing.parse_llm_response_with_strategy`; a
# fenced block counts). Anything else but PROSE_ONLY was recovered.
STRUCTURED = ("direct",)


def now_utc() -> datetime:
    """Explicit naive UTC, as every platform timestamp is written."""
    return datetime.now(UTC).replace(tzinfo=None)


def summary(base_con) -> dict:
    """How the opponent's answered turns in one dialectic were read.

    `turns` counts answered Elenchus-condition turns (the baseline's
    replies are prose by design and are not counted); `prose_only_at`
    and `recovered_at` are turn numbers among them, from 1 (in a study
    session, turn 1 is the first draft)."""
    rows = base_con.execute(
        "SELECT parse_strategy FROM turn_log WHERE mode = 'elenchus' AND outcome = 'ok' "
        "ORDER BY id"
    ).fetchall()
    prose_only_at, recovered_at, structured = [], [], 0
    for number, (strategy,) in enumerate(rows, 1):
        if strategy == PROSE_ONLY:
            prose_only_at.append(number)
        elif strategy in STRUCTURED:
            structured += 1
        else:
            recovered_at.append(number)
    return {
        "turns": len(rows),
        "structured": structured,
        "recovered": len(recovered_at),
        "prose_only": len(prose_only_at),
        "recovered_at": recovered_at,
        "prose_only_at": prose_only_at,
    }


def turn_number(base_con, turn_id: int) -> int:
    """A turn's number among the base's answered opponent turns, from 1."""
    row = base_con.execute(
        "SELECT COUNT(*) FROM turn_log WHERE mode = 'elenchus' AND outcome = 'ok' AND id <= ?",
        [turn_id],
    ).fetchone()
    return int(row[0] or 0)


def note(con, *, base_id: str, turn_id: int, turn_number: int, session_id: int | None) -> bool:
    """Record one prose-only turn on the platform. Idempotent per
    (base, turn). Returns whether a row was written; never raises."""
    try:
        con.execute(
            "INSERT INTO prose_only_turns "
            "(base_id, turn_id, turn_number, session_id, noted_at_utc) "
            "SELECT ?, ?, ?, ?, ? WHERE NOT EXISTS "
            "(SELECT 1 FROM prose_only_turns WHERE base_id = ? AND turn_id = ?)",
            [base_id, turn_id, turn_number, session_id, now_utc(), base_id, turn_id],
        )
        return True
    except Exception:
        logger.exception("Could not note prose-only turn %s of base %r", turn_id, base_id)
        return False


def for_session(con, session_id: int, base_id: str | None) -> list[int]:
    """The turn numbers of a study session's task that came back as prose
    only, in order — the turns on its task base (`base_id`), not the
    practice ones. Empty when the session has no task base yet."""
    if base_id is None:
        return []
    rows = con.execute(
        "SELECT turn_number FROM prose_only_turns WHERE session_id = ? AND base_id = ? "
        "ORDER BY turn_number",
        [session_id, base_id],
    ).fetchall()
    return [int(r[0]) for r in rows]
