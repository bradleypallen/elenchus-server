-- version: 31
-- description: The study's model-stability rules, as far as the application
-- carries them: one designated model per study, a check that it is the one
-- answering, and the drift-monitoring probe set run before each allocation
-- block. New tables only; nothing existing is altered.
--
--   * `study_model_designations` (designated_model.py) - the identifier a
--     study's dialogue inference runs on. One row per designation; the
--     newest is the study's designated model. A change is a documented
--     protocol event and carries its reason. Never updated or deleted.
--   * `model_checks` - one row each time someone asks the provider, from
--     the Study tab, which model is answering: what was requested, what
--     the provider reported, and whether that was the designated one.
--   * `probe_sets` (drift_probe.py) - a study's probe set as uploaded: the
--     commitment sets, each marked as expected to draw a tension or not,
--     with its SHA-256. A new upload is a new row; runs name the set they
--     used.
--   * `probe_runs` - one run of a probe set against the application as it
--     is configured: its purpose ('baseline', 'block' with the block's
--     number, or 'extra'), the model designated, requested and reported,
--     the prompt and sampling parameters in force, the two rates, and
--     whether they departed from the baseline. A row is updated as its run
--     progresses and once more when it ends.
--   * `probe_results` - what the model returned for each commitment set of
--     a run, verbatim, with the tensions it proposed.
--
-- Timestamps are explicit naive UTC.

CREATE SEQUENCE IF NOT EXISTS study_model_designations_seq START 1;

CREATE TABLE IF NOT EXISTS study_model_designations (
    id INTEGER PRIMARY KEY DEFAULT nextval('study_model_designations_seq'),
    study_id VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    reason VARCHAR NOT NULL,
    set_by INTEGER NOT NULL,
    set_at_utc TIMESTAMP NOT NULL
);

CREATE SEQUENCE IF NOT EXISTS model_checks_seq START 1;

CREATE TABLE IF NOT EXISTS model_checks (
    id INTEGER PRIMARY KEY DEFAULT nextval('model_checks_seq'),
    study_id VARCHAR NOT NULL,
    model_designated VARCHAR NOT NULL,
    model_requested VARCHAR NOT NULL,
    model_reported VARCHAR NOT NULL,
    outcome VARCHAR NOT NULL,
    error VARCHAR NOT NULL,
    request_id VARCHAR NOT NULL,
    checked_by INTEGER NOT NULL,
    checked_at_utc TIMESTAMP NOT NULL
);

CREATE SEQUENCE IF NOT EXISTS probe_sets_seq START 1;

CREATE TABLE IF NOT EXISTS probe_sets (
    id INTEGER PRIMARY KEY DEFAULT nextval('probe_sets_seq'),
    study_id VARCHAR NOT NULL,
    name VARCHAR NOT NULL,
    sha256 VARCHAR NOT NULL,
    item_count INTEGER NOT NULL,
    control_count INTEGER NOT NULL,
    content VARCHAR NOT NULL,
    uploaded_by INTEGER NOT NULL,
    uploaded_at_utc TIMESTAMP NOT NULL
);

CREATE SEQUENCE IF NOT EXISTS probe_runs_seq START 1;

CREATE TABLE IF NOT EXISTS probe_runs (
    id INTEGER PRIMARY KEY DEFAULT nextval('probe_runs_seq'),
    study_id VARCHAR NOT NULL,
    probe_set_id INTEGER NOT NULL,
    probe_set_sha256 VARCHAR NOT NULL,
    purpose VARCHAR NOT NULL,
    block INTEGER,
    model_designated VARCHAR NOT NULL,
    model_requested VARCHAR NOT NULL,
    models_reported VARCHAR NOT NULL,
    temperature DOUBLE,
    prompt_name VARCHAR NOT NULL,
    prompt_version VARCHAR NOT NULL,
    prompt_sha256 VARCHAR NOT NULL,
    elenchus_version VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    items_total INTEGER NOT NULL,
    items_ok INTEGER NOT NULL,
    items_failed INTEGER NOT NULL,
    tension_items INTEGER NOT NULL,
    tensions_total INTEGER NOT NULL,
    control_items INTEGER NOT NULL,
    spurious_items INTEGER NOT NULL,
    tension_rate DOUBLE,
    spurious_rate DOUBLE,
    flagged BOOLEAN,
    flag_detail VARCHAR NOT NULL,
    error VARCHAR NOT NULL,
    started_by INTEGER NOT NULL,
    started_at_utc TIMESTAMP NOT NULL,
    finished_at_utc TIMESTAMP
);

CREATE SEQUENCE IF NOT EXISTS probe_results_seq START 1;

CREATE TABLE IF NOT EXISTS probe_results (
    id INTEGER PRIMARY KEY DEFAULT nextval('probe_results_seq'),
    run_id INTEGER NOT NULL,
    item_key VARCHAR NOT NULL,
    expect_tension BOOLEAN NOT NULL,
    outcome VARCHAR NOT NULL,
    tensions INTEGER NOT NULL,
    new_tensions VARCHAR NOT NULL,
    raw_text VARCHAR NOT NULL,
    parse_strategy VARCHAR NOT NULL,
    response_model VARCHAR NOT NULL,
    request_id VARCHAR NOT NULL,
    latency_ms INTEGER NOT NULL,
    prompt_tokens INTEGER NOT NULL,
    completion_tokens INTEGER NOT NULL,
    error VARCHAR NOT NULL,
    at_utc TIMESTAMP NOT NULL
);
