-- version: 34
-- description: The consent form an expert judge completes before rating
-- (judge_consent.py). New table only; nothing existing is altered.
--
-- Judges have their own information letter and consent form. The form is
-- a study's, uploaded like the participants' (`consent_forms`, with
-- `audience = 'judge'` - the column has been there since migration 0032),
-- and a judge completes it in the application, signed in, before the
-- first pair opens: no consent, no rating.
--
-- `judge_consent_records` holds one row per consent given: the study, the
-- judge, the form answered (id, version, SHA-256), each statement's
-- answer, the typed name that stands for a signature, and the time. If
-- the study team asks a judge again - the form changed, or the judge
-- wants to change an answer - the standing row is marked set aside (who,
-- when, why; its one update) and the next consent is a new row. Nothing
-- is ever deleted. Timestamps are explicit naive UTC.

CREATE SEQUENCE IF NOT EXISTS judge_consent_records_seq START 1;

CREATE TABLE IF NOT EXISTS judge_consent_records (
    id INTEGER PRIMARY KEY DEFAULT nextval('judge_consent_records_seq'),
    study_id VARCHAR NOT NULL,
    judge_actor_id INTEGER NOT NULL,
    form_id INTEGER NOT NULL,
    form_version VARCHAR NOT NULL,
    form_sha256 VARCHAR NOT NULL,
    answers VARCHAR NOT NULL,
    typed_name VARCHAR NOT NULL,
    given_at_utc TIMESTAMP NOT NULL,
    set_aside_by INTEGER,
    set_aside_at_utc TIMESTAMP,
    set_aside_reason VARCHAR
);

CREATE INDEX IF NOT EXISTS judge_consent_records_judge_idx
    ON judge_consent_records (judge_actor_id, study_id);
