-- version: 35
-- description: Withdrawals (withdrawal.py). New table only; nothing
-- existing is altered.
--
-- The approved procedure: a participant may stop at any time; if someone
-- stops, the administrator asks whether what has been collected may be
-- kept, and if not it is deleted. A participant may ask for their data to
-- be deleted at any time before open publication; their sessions, texts
-- and records are then removed from the study server within 30 days.
-- Judges may likewise withdraw and have their ratings deleted. "Each
-- withdrawal is logged" - this table is that log.
--
-- One row per withdrawal: who (a participant, by id and code, or a judge),
-- in which study, whether the data was `kept` or `erased`, the day the
-- person asked (the 30 days run from it), an optional note in the staff's
-- own words, who recorded it and when. For an erasure the row is written
-- first - `erased_at_utc` NULL means it has begun and not finished - and
-- completed with what was removed (`erased`, a JSON object of counts per
-- kind of record; never any content). Rows are never deleted; a row is
-- updated once, when its erasure finishes. Timestamps are explicit naive
-- UTC.

CREATE SEQUENCE IF NOT EXISTS withdrawals_seq START 1;

CREATE TABLE IF NOT EXISTS withdrawals (
    id INTEGER PRIMARY KEY DEFAULT nextval('withdrawals_seq'),
    study_id VARCHAR NOT NULL,
    subject VARCHAR NOT NULL,
    participant_id INTEGER,
    participant_code VARCHAR,
    judge_actor_id INTEGER,
    data VARCHAR NOT NULL,
    asked_on DATE NOT NULL,
    note VARCHAR NOT NULL,
    recorded_by INTEGER NOT NULL,
    recorded_by_name VARCHAR NOT NULL,
    recorded_at_utc TIMESTAMP NOT NULL,
    erased VARCHAR,
    erased_at_utc TIMESTAMP
);

CREATE INDEX IF NOT EXISTS withdrawals_study_idx ON withdrawals (study_id);
