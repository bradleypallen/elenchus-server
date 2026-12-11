-- version: 30
-- description: What the session protocol asks the administrator to do
-- and to write down, and the application had no place for.
--
--   * `session_clock_adjustments` (session_clock.py) - the task clock
--     can be paused and resumed, and time lost to a failure can be given
--     back. One row per pause (`kind = 'pause'`: `started_at_utc`, then
--     `ended_at_utc` and `seconds` when it is resumed; a row with no end
--     is the pause in force) and one per amount of time given back
--     (`kind = 'time_lost'`: `seconds`, with the protocol deviation
--     logged in the same act in `deviation_id`). Time on the task is the
--     time since the task began, less the pauses, less the time given
--     back. A pause row is updated once, when the clock is resumed;
--     nothing is ever deleted.
--   * `session_log_entries` (session_log.py) - the administrator's log
--     of a session, completed before leaving the call: whether consent
--     was confirmed aloud, anything the participant said about
--     foreknowledge, distress or the procedure, the model identifier the
--     application showed, and who filled it in. Everything else on the
--     protocol's log sheet is read from what the application already
--     records. Every submission is kept; the newest is the session's log.
--   * `session_deviations.minutes` - the length of a deviation, when it
--     has one (the protocol: "with its length and cause"). NULL = not
--     given.
--
-- Timestamps are explicit naive UTC.

CREATE SEQUENCE IF NOT EXISTS session_clock_adjustments_seq START 1;

CREATE TABLE IF NOT EXISTS session_clock_adjustments (
    id INTEGER PRIMARY KEY DEFAULT nextval('session_clock_adjustments_seq'),
    session_id INTEGER NOT NULL,
    kind VARCHAR NOT NULL,
    started_at_utc TIMESTAMP NOT NULL,
    ended_at_utc TIMESTAMP,
    seconds INTEGER,
    reason VARCHAR NOT NULL,
    started_by INTEGER,
    ended_by INTEGER,
    deviation_id INTEGER
);

CREATE SEQUENCE IF NOT EXISTS session_log_entries_seq START 1;

CREATE TABLE IF NOT EXISTS session_log_entries (
    id INTEGER PRIMARY KEY DEFAULT nextval('session_log_entries_seq'),
    session_id INTEGER NOT NULL,
    consent_confirmed BOOLEAN NOT NULL,
    remarks VARCHAR NOT NULL,
    model_configured VARCHAR NOT NULL,
    models_reported VARCHAR NOT NULL,
    form_version VARCHAR NOT NULL,
    logged_by INTEGER NOT NULL,
    logged_by_name VARCHAR NOT NULL,
    logged_at_utc TIMESTAMP NOT NULL
);

ALTER TABLE session_deviations ADD COLUMN minutes INTEGER;
