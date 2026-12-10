-- version: 27
-- description: The record of every backup run (backup.py).
--
-- Backups used to happen only when an admin pressed a button, and the
-- only trace was the archive itself. They now also run on a schedule,
-- are encrypted, and are copied off the machine; `backup_runs` is the
-- record of each attempt, made by hand or by the scheduler, finished or
-- failed:
--
--   run_kind      'scheduled' | 'manual'
--   actor_id      who pressed the button; NULL for the scheduler
--   outcome       'ok' | 'partial' (the archive exists but some
--                 dialectic could not be dumped) | 'failed'
--   archive       the archive's file name (never a path)
--   sha256        of the archive as stored, so a copy can be checked
--   encrypted     whether it was encrypted (ELENCHUS_BACKUP_KEY set)
--   copy_outcome  what happened to the copy off the machine:
--                 'not_configured' | 'copied' | 'up_to_date' |
--                 'refused_unencrypted' | 'failed'
--   pruned_*      how many archives the retention rule deleted, in the
--                 local directory and in the copy
--
-- The scheduler reads this table to decide whether today's backup is
-- still owed, so a restart neither repeats nor skips one. Rows are
-- never updated or deleted. Timestamps are explicit naive UTC
-- (`backup.now_utc`), not CURRENT_TIMESTAMP.

CREATE SEQUENCE IF NOT EXISTS backup_runs_seq START 1;

CREATE TABLE IF NOT EXISTS backup_runs (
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
    CHECK (run_kind IN ('scheduled', 'manual')),
    CHECK (outcome IN ('ok', 'partial', 'failed'))
);

CREATE INDEX IF NOT EXISTS backup_runs_started_idx ON backup_runs (started_at);
