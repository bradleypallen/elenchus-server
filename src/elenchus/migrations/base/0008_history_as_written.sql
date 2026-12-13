-- version: 8
-- description: How many of the opponent's earlier replies a turn sent
-- back to the model as the model wrote them.
--
-- From 0.29.0 the Elenchus-condition opponent is sent its own earlier
-- replies as it wrote them (each one's `turn_log.raw_text`, its
-- structured answer), not as the prose the respondent was shown
-- (`conversation.content`). Shown only the prose, the model followed
-- that example and answered in prose too, mostly around the third and
-- fourth turns, and those turns recorded no claims and no tensions.
-- This column is the number of earlier replies in a turn's request that
-- were replaced by what the model wrote; a reply with no turn-log row
-- (from before base migration 0003) is sent as stored. NULL on every
-- turn recorded before 0.29.0 and on the baseline, whose replies are
-- stored as written. `turn_log.messages_sent` rebuilds a turn's request
-- from it.

ALTER TABLE turn_log ADD COLUMN history_as_written INTEGER;
