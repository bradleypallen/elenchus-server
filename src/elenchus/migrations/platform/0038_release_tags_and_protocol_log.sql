-- version: 38
-- description: The application release each session ran under, and the
-- study's protocol log. New tables only; nothing existing is altered.
--
-- The data management plan:
--
--   "Each session record will carry the participant ID, sequence,
--    condition, topic, dates, the application release tag, the model
--    identifier returned on every call, ..."
--
--   `session_releases` - one row per session and release: the release in
--   force when the session opened, and any other it was moved on under
--   (a session that spans an upgrade has two rows). Written where a
--   session is created and where its state changes.
--
--   "An append-only deviations log will record protocol deviations,
--    withdrawals and data requests from the first pilot session."
--
--   `study_log_entries` - what the other two logs cannot hold: a
--   deviation not tied to one session, and a data request (someone asks
--   to see or correct what is held about them). A session's deviations
--   are in `session_deviations` and withdrawals in `withdrawals`; the
--   three together are the plan's log.
--
-- Neither table is ever updated or deleted from. Timestamps are explicit
-- naive UTC.

CREATE TABLE IF NOT EXISTS session_releases (
    session_id INTEGER NOT NULL,
    release VARCHAR NOT NULL,
    first_seen_at_utc TIMESTAMP NOT NULL,
    PRIMARY KEY (session_id, release)
);

CREATE SEQUENCE IF NOT EXISTS study_log_entries_seq START 1;

CREATE TABLE IF NOT EXISTS study_log_entries (
    id INTEGER PRIMARY KEY DEFAULT nextval('study_log_entries_seq'),
    study_id VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    participant_code VARCHAR NOT NULL,
    happened_on DATE NOT NULL,
    note VARCHAR NOT NULL,
    logged_by INTEGER NOT NULL,
    logged_by_name VARCHAR NOT NULL,
    logged_at_utc TIMESTAMP NOT NULL
);

CREATE INDEX IF NOT EXISTS study_log_entries_study_idx ON study_log_entries (study_id);
