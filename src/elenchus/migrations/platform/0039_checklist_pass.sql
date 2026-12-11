-- version: 39
-- description: The checklist pass (coverage_checklist.py). New table only;
-- nothing existing is altered.
--
-- A judge who has read the coverage checklist knows what "coverage" is
-- supposed to mean, and their four ratings stop being independent of it.
-- So the checklist is a pass of its own, after the ratings: a judge rates
-- and ranks every pair with no checklist in sight, and the checklist
-- opens only once the study team has said that no more pairs will be
-- assigned - `checklist_passes`, one row per study, written once.
-- From then on nothing more is assigned in that study, and a judge whose
-- queue is complete can no longer change a rating or a ranking.
--
-- Never updated or deleted. Timestamps are explicit naive UTC.

CREATE TABLE IF NOT EXISTS checklist_passes (
    study_id VARCHAR PRIMARY KEY,
    opened_by INTEGER NOT NULL,
    opened_at_utc TIMESTAMP NOT NULL
);
