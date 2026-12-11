-- version: 37
-- description: A participant's review of their own material before open
-- release (material_review.py). New tables only; nothing existing is
-- altered.
--
-- The information letter: "Before anything of yours is released, we send
-- you your own material. You then have 14 days to ask us to remove
-- passages or to withhold any item entirely."
--
--   * `material_reviews` - one row per participant, written when their
--     review opens: by the platform itself when their last session ends
--     (`opened_by` NULL), or by a member of staff for someone it could
--     not open for. `closes_at_utc` is 14 days later, and is never moved.
--   * `material_review_choices` - what the participant asked for, each
--     time they saved: which items to withhold, which passages of which
--     items to remove (by position, with the SHA-256 of each passage so a
--     mismatch can be seen), and whether they said they have finished.
--     Every submission is kept; the newest counts.
--
-- Nothing is ever deleted or updated. Timestamps are explicit naive UTC.

CREATE TABLE IF NOT EXISTS material_reviews (
    participant_id INTEGER PRIMARY KEY,
    study_id VARCHAR NOT NULL,
    opened_at_utc TIMESTAMP NOT NULL,
    closes_at_utc TIMESTAMP NOT NULL,
    opened_by INTEGER
);

CREATE SEQUENCE IF NOT EXISTS material_review_choices_seq START 1;

CREATE TABLE IF NOT EXISTS material_review_choices (
    id INTEGER PRIMARY KEY DEFAULT nextval('material_review_choices_seq'),
    participant_id INTEGER NOT NULL,
    submitted_at_utc TIMESTAMP NOT NULL,
    choices VARCHAR NOT NULL,
    finished BOOLEAN NOT NULL
);

CREATE INDEX IF NOT EXISTS material_review_choices_participant_idx
    ON material_review_choices (participant_id);
