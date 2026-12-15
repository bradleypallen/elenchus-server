-- version: 41
-- description: A backup by itself when a study session ends
-- (backup_schedule.py).
--
-- The daily backup can lose a day: a server that fails in the evening
-- takes that day's sessions with it, and a participant cannot do a
-- session again. So a study session that reaches the end of its task, or
-- any later step, asks for a backup, and the scheduler makes one within
-- minutes.
--
-- `backup_requests` - one row per such step: the session and the state it
-- moved to. Written where the state changes (`pdb.advance_session_state`),
-- so no route can forget it. A request is met by any backup that started
-- after it and did not fail; nothing marks the row, so a restart neither
-- repeats nor skips one. Rows are never updated or deleted. Timestamps are
-- explicit naive UTC.
--
-- `backup_runs.run_kind` gains 'after_session'. DuckDB cannot alter a
-- CHECK constraint, so the table is rebuilt with the wider one; ids, the
-- sequence default and the index are kept.

CREATE SEQUENCE IF NOT EXISTS backup_requests_seq START 1;

CREATE TABLE IF NOT EXISTS backup_requests (
    id INTEGER PRIMARY KEY DEFAULT nextval('backup_requests_seq'),
    session_id INTEGER NOT NULL,
    state VARCHAR NOT NULL,
    requested_at_utc TIMESTAMP NOT NULL
);

CREATE TABLE backup_runs_v41 (
    id INTEGER PRIMARY KEY DEFAULT nextval('backup_runs_seq'),
    started_at TIMESTAMP NOT NULL,
    finished_at TIMESTAMP,
    run_kind VARCHAR NOT NULL,
    actor_id INTEGER,
    outcome VARCHAR NOT NULL,
    archive VARCHAR,
    size_bytes BIGINT,
    sha256 VARCHAR,
    encrypted BOOLEAN,
    bases_dumped INTEGER,
    bases_failed INTEGER,
    copy_outcome VARCHAR,
    copy_detail VARCHAR,
    pruned_local INTEGER,
    pruned_copy INTEGER,
    duration_ms BIGINT,
    error VARCHAR,
    CHECK (run_kind IN ('scheduled', 'manual', 'after_session')),
    CHECK (outcome IN ('ok', 'partial', 'failed'))
);

INSERT INTO backup_runs_v41
    (id, started_at, finished_at, run_kind, actor_id, outcome, archive, size_bytes, sha256,
     encrypted, bases_dumped, bases_failed, copy_outcome, copy_detail, pruned_local,
     pruned_copy, duration_ms, error)
SELECT id, started_at, finished_at, run_kind, actor_id, outcome, archive, size_bytes, sha256,
       encrypted, bases_dumped, bases_failed, copy_outcome, copy_detail, pruned_local,
       pruned_copy, duration_ms, error
FROM backup_runs;

DROP INDEX IF EXISTS backup_runs_started_idx;
DROP TABLE backup_runs;
ALTER TABLE backup_runs_v41 RENAME TO backup_runs;

CREATE INDEX IF NOT EXISTS backup_runs_started_idx ON backup_runs (started_at);
