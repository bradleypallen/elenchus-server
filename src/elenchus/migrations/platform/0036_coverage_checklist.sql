-- version: 36
-- description: The judges' coverage checklist (coverage_checklist.py).
-- New tables only; nothing existing is altered.
--
-- The judges' letter: "For each text, you complete a short checklist of
-- points drawn from published documentation on the topic."
--
--   * `coverage_checklists` - a study's checklist as the study team
--     uploaded it: the points for each of the study's two topics, the
--     answer options, its version and SHA-256. A new upload is a new row;
--     the newest is the one judges are shown.
--   * `text_checklist_responses` - a judge's answers for one text: the
--     assignment (judge x text), the checklist answered (id, version,
--     SHA-256), which topic's points, and the answer to each point. Every
--     submission is kept; the newest counts, as for ratings.
--
-- Nothing is deleted or updated - except that a judge's responses go with
-- their ratings if the judge withdraws and asks for them to be erased
-- (withdrawal.py). Timestamps are explicit naive UTC.

CREATE SEQUENCE IF NOT EXISTS coverage_checklists_seq START 1;

CREATE TABLE IF NOT EXISTS coverage_checklists (
    id INTEGER PRIMARY KEY DEFAULT nextval('coverage_checklists_seq'),
    study_id VARCHAR NOT NULL,
    version VARCHAR NOT NULL,
    sha256 VARCHAR NOT NULL,
    content VARCHAR NOT NULL,
    uploaded_by INTEGER NOT NULL,
    uploaded_at_utc TIMESTAMP NOT NULL
);

CREATE SEQUENCE IF NOT EXISTS text_checklist_responses_seq START 1;

CREATE TABLE IF NOT EXISTS text_checklist_responses (
    id INTEGER PRIMARY KEY DEFAULT nextval('text_checklist_responses_seq'),
    assignment_id INTEGER NOT NULL,
    checklist_id INTEGER NOT NULL,
    checklist_version VARCHAR NOT NULL,
    checklist_sha256 VARCHAR NOT NULL,
    topic VARCHAR NOT NULL,
    answers VARCHAR NOT NULL,
    submitted_at_utc TIMESTAMP NOT NULL
);

CREATE INDEX IF NOT EXISTS text_checklist_responses_assignment_idx
    ON text_checklist_responses (assignment_id);
