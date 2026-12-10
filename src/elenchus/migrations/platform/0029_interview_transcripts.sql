-- version: 29
-- description: Interview transcripts (interview_transcripts.py): the text
-- of a participant's comparative interview, uploaded by the interviewer,
-- with the confirmation that the audio has been deleted.
--
-- Each participant is interviewed once, after the second session. The
-- interview is audio-recorded on the interviewer's own device and
-- transcribed there; the transcript is uploaded here and the audio - with
-- every local copy - is deleted within 72 hours. Audio never reaches the
-- server. One row per upload:
--
--   content                 the transcript, plain text; '' once removed
--   size_bytes / word_count / sha256
--                           of the text as uploaded - kept after a removal,
--                           so the row still says what was held
--   interview_date          the day the interview took place (the
--                           interviewer's date); the 72 hours run from it
--   audio_deleted_*         who confirmed the deletion and when, and the
--                           version of the statement they confirmed
--                           (interview_transcripts.STATEMENT_VERSION)
--   removed_*               who took the transcript out again, when and why
--
-- A participant has at most one transcript that has not been removed; the
-- module enforces it (a second upload is refused until the first is
-- removed). The text is identifying and is read only by administrators,
-- one download at a time, each entered in the audit log; it is in no
-- export. Timestamps are explicit naive UTC. There is deliberately no
-- index beyond the primary key: the table has a few dozen rows and its
-- rows are updated.

CREATE SEQUENCE IF NOT EXISTS interview_transcripts_seq START 1;

CREATE TABLE IF NOT EXISTS interview_transcripts (
    id INTEGER PRIMARY KEY DEFAULT nextval('interview_transcripts_seq'),
    study_id VARCHAR NOT NULL,
    participant_id INTEGER NOT NULL,
    interview_date DATE NOT NULL,
    content VARCHAR NOT NULL,
    size_bytes INTEGER NOT NULL,
    word_count INTEGER NOT NULL,
    sha256 VARCHAR NOT NULL,
    uploaded_by INTEGER NOT NULL,
    uploaded_at_utc TIMESTAMP NOT NULL,
    audio_deleted_by INTEGER,
    audio_deleted_at_utc TIMESTAMP,
    statement_version VARCHAR,
    removed_by INTEGER,
    removed_at_utc TIMESTAMP,
    removed_reason VARCHAR
);
