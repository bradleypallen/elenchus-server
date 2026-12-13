-- version: 9
-- description: The answer format a turn's call was constrained by, and
-- why the provider says the reply ended.
--
-- From 0.29.0 the Elenchus-condition opponent's call carries the JSON
-- schema its answer must follow (structured outputs, answer_format.py),
-- so that an answer in prose only - which records no claims and no
-- tensions - cannot be produced. `output_schema` is the label of the
-- schema the call carried (`opponent/YYYY-MM-DD`); NULL when none was
-- sent: every turn before 0.29.0, the baseline, a call to an
-- OpenAI-compatible provider, and Phase B. `stop_reason` is the
-- provider's own word on why the reply ended (`end_turn`, `max_tokens`,
-- `refusal`, or OpenAI's `stop`, `length`); a reply cut off by the token
-- limit may fall short of its format. NULL before 0.29.0 and for a call
-- that failed.

ALTER TABLE turn_log ADD COLUMN output_schema VARCHAR;
ALTER TABLE turn_log ADD COLUMN stop_reason VARCHAR;
