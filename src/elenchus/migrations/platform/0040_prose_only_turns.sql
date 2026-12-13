-- version: 40
-- description: Turns the Elenchus-condition opponent answered in prose
-- only (reply_structure.py). New table only; nothing existing is altered.
--
-- Each opponent turn should come back as a structured answer: speech
-- acts, tensions and the prose the respondent reads. When the model
-- answers in prose only, the turn records no claims and no tensions and
-- the respondent is shown no tension to accept or contest - the
-- treatment the study tests is not delivered on that turn. The base's
-- `turn_log.parse_strategy` says so (`plain_text_fallback`), but the
-- roster reads only the platform database, so each such turn is noted
-- here as well, when it happens: the session's row and the to-do list
-- show it while the study runs.
--
-- One row per prose-only turn: the base, the turn's id in that base's
-- turn log, its number among the base's answered opponent turns (from
-- 1), and the study session the base belongs to (NULL for an ordinary
-- dialectic). Never updated or deleted. Timestamps are explicit naive UTC.

CREATE TABLE IF NOT EXISTS prose_only_turns (
    base_id VARCHAR NOT NULL,
    turn_id INTEGER NOT NULL,
    turn_number INTEGER NOT NULL,
    session_id INTEGER,
    noted_at_utc TIMESTAMP NOT NULL,
    PRIMARY KEY (base_id, turn_id)
);

CREATE INDEX IF NOT EXISTS prose_only_turns_session_idx ON prose_only_turns (session_id);
