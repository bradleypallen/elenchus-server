-- version: 32
-- description: The consent form a participant completes before a first
-- session (consent.py). New tables only; nothing existing is altered.
--
-- The approved procedure: "Before the first session the participant
-- completes an electronic consent form. No session takes place without it,
-- and the completed form is stored with its version and date." Two of the
-- form's statements are choices that decide what may be released - open
-- publication of the participant's material, and quotation from the
-- interview - so the answers are stored as data, not as a picture of a form.
--
--   * `consent_forms` - a study's consent form as the study team uploaded
--     it: its version and date, its statements (each required or a choice),
--     the researcher's statement, and its SHA-256. A new upload is a new
--     row; the newest is the form people are shown; a record names the
--     form it answered.
--   * `consent_records` - one row per time a participant is asked. It is
--     created with the personal link the form is reached by (`token`,
--     `status = 'requested'`), filled in when the participant submits the
--     form (`status = 'given'`: the form answered, each statement's answer,
--     the typed name that stands for a signature, the time), and completed
--     by the researcher's statement (who and when). Asking again - after
--     the form has changed, or to change an answer - is a new row; the
--     newest row is the participant's standing consent, and earlier rows
--     are kept. A row is updated when the form is submitted and when the
--     researcher's statement is added; nothing is ever deleted.
--
-- The typed name identifies the person. Consent records are read by the
-- study's own staff, and are in no export - the export carries, under the
-- participant's code, only whether consent was given and the two choices
-- that govern release. Timestamps are explicit naive UTC.

CREATE SEQUENCE IF NOT EXISTS consent_forms_seq START 1;

CREATE TABLE IF NOT EXISTS consent_forms (
    id INTEGER PRIMARY KEY DEFAULT nextval('consent_forms_seq'),
    study_id VARCHAR NOT NULL,
    audience VARCHAR NOT NULL,
    version VARCHAR NOT NULL,
    form_date DATE NOT NULL,
    sha256 VARCHAR NOT NULL,
    content VARCHAR NOT NULL,
    uploaded_by INTEGER NOT NULL,
    uploaded_at_utc TIMESTAMP NOT NULL
);

CREATE SEQUENCE IF NOT EXISTS consent_records_seq START 1;

CREATE TABLE IF NOT EXISTS consent_records (
    id INTEGER PRIMARY KEY DEFAULT nextval('consent_records_seq'),
    study_id VARCHAR NOT NULL,
    participant_id INTEGER NOT NULL,
    token VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    reason VARCHAR NOT NULL,
    requested_by INTEGER,
    requested_at_utc TIMESTAMP NOT NULL,
    form_id INTEGER,
    form_version VARCHAR,
    form_sha256 VARCHAR,
    answers VARCHAR,
    typed_name VARCHAR,
    given_at_utc TIMESTAMP,
    researcher_by INTEGER,
    researcher_name VARCHAR,
    researcher_at_utc TIMESTAMP
);
