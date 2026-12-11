-- version: 33
-- description: One personal link per participant (participant_page.py).
-- New table only; nothing existing is altered.
--
-- Until now a participant was sent a link for the consent form and a link
-- for each session - three things for the session administrator to copy,
-- send and keep apart, and a fourth to come for the review of their own
-- material. `participant_pages` holds one unguessable token per
-- participant: the address of a page of their own, where they complete
-- the consent form, start each session when it is open, and are told why
-- when it is not. The administrator sends it once.
--
-- The token is made when the participant is enrolled (or, for someone
-- enrolled before this release, when the staff ask for it), and is never
-- changed: asking for consent again does not move a participant's page.
-- Session links and consent links issued before go on working.

CREATE TABLE IF NOT EXISTS participant_pages (
    participant_id INTEGER PRIMARY KEY,
    token VARCHAR NOT NULL,
    created_by INTEGER,
    created_at_utc TIMESTAMP NOT NULL
);
