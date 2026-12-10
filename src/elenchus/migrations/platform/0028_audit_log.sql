-- version: 28
-- description: The audit log (audit_log.py): who signed in, made or
-- downloaded an export, downloaded a key from codes to names, looked at
-- the participant register, or uploaded a file - and when.
--
-- The study's data management plan promises that sign-ins, exports,
-- views of the identifier key and uploads are logged with user and
-- time. Until now the exports and the key downloads were lines in the
-- server journal, which only the person with access to the machine can
-- read and which rotates. `audit_log` is that record inside the
-- application, where the administrators can read it.
--
--   action = 'login'              a session was issued (`detail.method`)
--   action = 'export_made'        a study export or research export was built
--   action = 'export_downloaded'  one of those archives was downloaded
--   action = 'key_downloaded'     the key from codes back to names was downloaded
--   action = 'register_viewed'    the participant register (code and name
--                                 side by side) was shown on screen; at most
--                                 one row per person, study and hour
--   action = 'upload'             a file was uploaded
--
-- There is deliberately no CHECK on `action`: the vocabulary lives in
-- `audit_log.ACTIONS`, the module is the only writer, and a new kind of
-- act must not need the table rebuilt. `actor_name` / `actor_kind` are
-- copied at the time, so the log reads on its own after an account is
-- renamed or closed; `actor_id` is NULL for an act done on the server
-- itself by nobody signed in. `detail` is JSON and holds figures and
-- file names only, never content. Rows are never updated or deleted.
-- Timestamps are explicit naive UTC (`audit_log.now_utc`).

CREATE SEQUENCE IF NOT EXISTS audit_log_seq START 1;

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY DEFAULT nextval('audit_log_seq'),
    at_utc TIMESTAMP NOT NULL,
    actor_id INTEGER,
    actor_name VARCHAR,
    actor_kind VARCHAR,
    action VARCHAR NOT NULL,
    subject VARCHAR,
    study_id VARCHAR,
    detail VARCHAR
);

CREATE INDEX IF NOT EXISTS audit_log_at_idx ON audit_log (at_utc);
