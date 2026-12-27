# The Opponent's Prompts

The words the LLM runs under are part of the study's method, so they are
kept the way the method is kept: as files, under version labels, with a
history, and a test that fails the moment one changes by accident.

## Where they live

Each prompt is a file in `src/elenchus/prompts/`, one per *family*:

| Family | File | Used for |
| --- | --- | --- |
| `elenchus` | `elenchus.md` | The Elenchus-condition opponent (the study's default, the dialectic interface) |
| `baseline` | `baseline.md` | The baseline assistant of the comparison condition; the topic is appended at run time |
| `phase_b` | `phase_b.md` | The Elenchus prompt plus the theory-articulation speech acts; off unless `ELENCHUS_ENABLE_PHASE_B` is set, never used in the study |

A file is a short header and then the text, byte for byte:

```text
---
family: elenchus
version: elenchus/2026-06-10
date: 2026-06-10
changed: one or two lines on what this revision changed and why
---
You are the opponent in an Elenchus dialectic ...
```

The `version` is the **label**: the family, a slash, and the date of the
revision. The text after the header is what the LLM is sent; the
server's fingerprint of it (SHA-256) is what the capture log records.

## What is recorded

Every exchange with the LLM writes a row to the dialectic's turn log
with the prompt's **name** (`sloan`, `baseline` or `phase_b`), its
**version label** and the **SHA-256 of the text as sent** — for the
baseline, that is the text with the topic appended, so the hash varies
by topic while the label does not. The study export's manifest lists the
label and hash of each family in force when the export was made, beside
the versions of Elenchus, pyNMMS and DuckDB. The System tab shows the
same block, and the server log prints it at startup.

So a session can always be traced to the exact wording it ran under, and
an export can state, in one line, which prompt a registered study used.

## What else the model is sent

The prompt is the system text. With it, at every turn, the model is sent:

1. **the conversation so far, whole** — every message of the session, in
   order, the same in both conditions — with **the model's own earlier
   replies as it wrote them**. For the opponent, a reply as written is
   its structured answer (the speech acts, the tensions and the prose);
   the respondent is shown only the prose, and only the prose is stored in
   the conversation. The baseline assistant's replies are prose to begin
   with and are stored as written;
2. **the turn itself** — for the opponent, the formal position in full
   (commitments, denials, tensions, implications, retractions), the
   respondent's draft as it stands and as it stood when the model last
   read it, and what the respondent said; for the baseline assistant, the
   draft as it stands and the message. A participant who presses *Send my
   changes* has said, in both conditions, "I've revised my text."; that a
   button sent it is recorded (`action_context`), not sent. This part is recorded word for word in the
   turn log (`request_content`). When an accept, contest or retract
   **button** sent the message, the opponent's turn also carries a note
   that the state already reflects the act (`[NOTE: This action was
   applied via the UI …]`). From 0.30.0 the note is added only when a
   button sent the message — the page says so in the message's
   `context`, which the turn log records (`action_context`); until then
   it was added to any message beginning with the buttons' wording, so a
   respondent who *typed* "I accept tension T1." was told the act had
   been applied when nothing had.

So what the model saw at any turn is the stored conversation up to that
turn, with the opponent's replies taken from the earlier turns' rows
(`raw_text`), plus that turn's row; `turn_log.messages_sent` rebuilds it.
The turn log's `history_window` is the number of earlier messages that
were sent, and `history_as_written` how many of the opponent's replies
among them were sent as it wrote them (a reply stored before the turn
log existed has nothing else to send, and goes as stored).

There is a ceiling of 100 exchanges, for an ordinary dialectic that goes
on for weeks; past it the oldest messages are left out. A study session
cannot reach it — that would be an exchange every 36 seconds for the
hour.

| Release | What was sent of the conversation |
| --- | --- |
| 0.29.0 – | All of it, in both conditions; the opponent's own replies as it wrote them. |
| 0.28.0 | All of it, in both conditions. No summary. The opponent's replies as the prose the respondent was shown. |
| – 0.27.0 | **Opponent:** the last six exchanges; after the tenth turn, a "rolling summary" ahead of them, made by a call of its own every tenth turn. The summary was always made from turns 6–10, from the first 200 characters of each message, and each replaced the last, so that by turn 21 nine turns were in neither the summary nor the six exchanges. It was sent as a user message followed by the assistant line *"Understood. I have the dialectical context."*, which the model had not written. Only the latest summary's text was kept (`meta.summary` in the dialectic's file); the turn log records, per turn, whether one was sent (`summary_included`), not its text. **Baseline:** the last eight exchanges, no summary. |

Until 0.32.0 the draft "at the previous turn" was that of the previous
*attempt*: after a call that failed, the next turn told the model that
the text was unchanged when it had not read the change. The turn log
shows any such case — a turn whose `draft_snapshot_id` is that of a
failed turn (`outcome` = `llm_error`) just before it.

A session recorded before 0.28.0 that went past seven turns is one in
which the model did not have the whole conversation; `history_window` and
`summary_included` in its turn log say, turn by turn, what it had.

**Why the replies as written (0.29.0).** Up to 0.28.0 the opponent was
sent its earlier replies as the prose the respondent had read, and it
followed that example: it answered in prose too, with no speech acts and
no tensions, so those turns recorded nothing and showed no tension to the
respondent. In a rehearsal with the study's model (claude-opus-4-8,
December 2026) 18 of the first 46 opponent turns came back as prose only, and the
third turn did in all nine sessions that reached it; the AWS machine's
own records had 8 of 35. One such third turn, replayed five times as it
had been sent, came back structured once; with the replies as the model
wrote them, five times out of five. Then 51 turns in eight new sessions
with the replies as written: none prose only, none needing recovery; the
rate of tensions per structured turn unchanged; about a quarter more
input by the sixth turn. The parse strategy of every turn
is in the turn log (`parse_strategy`; `plain_text_fallback` is a turn
answered in prose).

## The answer format

Asking for a format is not the same as getting it: a model that follows a
format instruction can stop following it. So from 0.29.0 the opponent's
call also carries the **shape its answer must have** — a JSON schema of
the speech acts, the tensions and the prose, `src/elenchus/answer_format.py`
— and the provider constrains the model's output to it as it is generated
(Anthropic's *structured outputs*, `output_config.format`). An answer in
prose only can then not be produced at all. The prompt is unchanged: it
describes the same object, field by field.

| Label | SHA-256 of the schema | First shipped | What it holds |
| --- | --- | --- | --- |
| `opponent/2026-12-13` | `0eb796d302b970eda7bd52719060095f152fb9d2e40cf74f48a40acfe1e14754` | 0.29.0 | `speech_acts` (the six types; `proposition`, `target_tension_id`, `old_proposition`, `source` optional), `new_tensions` (`gamma`, `delta`, `reason`), `response`. |

The hash is of the schema as canonical JSON (`answer_format.canonical`).

Checked against the study's model (claude-opus-4-8, December 2026), like
for like with the runs that found the failure: 55 turns in nine
sessions, every one held to the format and ended normally, none prose
only; tensions and claims per turn, reply length and time per turn as
with the replies-as-written fix alone. The schema adds about 450 input
tokens a turn.

- **Where it applies:** the Elenchus opponent's turns — a participant's,
  and the probe set's, which must be asked the same way — on the
  Anthropic protocol, with the Phase B speech acts off (the study's
  setting). Not the baseline assistant, whose answers are prose by
  design, nor the report summary or the model check. An
  OpenAI-compatible provider is not sent it (support varies by
  provider); those turns are recorded as unconstrained.
- **What is recorded:** each turn's `turn_log.output_schema` is the
  label the call carried (NULL: none), and `stop_reason` why the
  provider says the reply ended. A reply ended by the token limit
  (`max_tokens`) can fall short of the format, and a safety refusal
  (`refusal`) may not follow it; both are logged at WARNING, and a turn
  that came back without its structure all the same is counted as
  prose only (`reply_structure.py`) and named in the roster's to-do
  list. The export manifest's `versions.answer_format` and the System
  tab carry the label and hash.
- **Changing it** is model input in a study, as a prompt edit is: a new
  label (`opponent/YYYY-MM-DD`), the pins in `tests/test_answer_format.py`,
  this table and the changelog, together.

## History

| Label | SHA-256 of the text | First shipped | What changed |
| --- | --- | --- | --- |
| `elenchus/2026-12-13` | `95537e07551f8222a42d69ebb7bbf57b0e40a2a91aadfe86363ef5d30967016c` | 0.30.0 | **Acts in words.** An acceptance or contest of a tension still open, or a retraction of a proposition still held, made in the respondent's own words is the opponent's to record, however it is put; the reply must never call a tension accepted, contested, resolved or an implication, or a proposition retracted, unless the state shows it or the answer records it. The rule for button actions is unchanged, as is everything else. See "Why acts in words" below. |
| `elenchus/2026-10-07` | `f17ed75472408458357a65ad2a4d3263090717507f9e0f84d4e43386c2ac5758` | 0.14.0 (through 0.29.0) | **THE TEXT.** The respondent's written draft is the authoritative statement of their position: the first draft is the positum, changes to the draft are speech acts marked `"source": "text"`, tensions may be raised within the draft and between draft and position, the opponent never writes prose for the respondent ([design note](https://github.com/bradleypallen/elenchus-server/blob/main/design-notes/text-as-positum.md)). Speech acts, tension construction and UI-driven actions unchanged. |
| `baseline/2026-10-07` | `10ca0bbfe36a495f19d113af68caa8129311f3d450386f9c4dd3870137787bac` | 0.14.0 | The assistant sees the expert's draft — the first message is the first draft, later ones carry the text as it stands — and may help with it as an assistant would, drafting included: the natural comparator. |
| `elenchus/2026-06-10` | `9980b4e85362740c36fbb218c7b090af966f5b7007f4cc0cdfc7c8146e3c0f50` | 0.2.0 (through 0.13.1; as a file from 0.11.0) | The Elenchus-condition opponent as frozen for the Sloan Foundation-funded study: the six speech acts, tension construction, the UI-driven-actions rule. Unchanged since the Phase B firewall of 2026-06-10. |
| `baseline/2026-09-19` | `ac7119d9bd28700c913fef51e4ce4b7fa01ae0325cc1a97cc62969040dd1bb20` | 0.4.0 (through 0.13.1; as a file from 0.11.0) | The baseline assistant for the prose-introduction task, rewritten when the writing pane arrived. The hash is of the template; each session's recorded hash includes its topic. |
| `phase_b/2026-06-10` | `85b67c96f7a8638b1cec8aa32b3052e7afc06f509a0d77b06dd5e3ee88f8bf9c` | 0.2.0 (as a file from 0.11.0) | The Elenchus prompt plus `ASSERT_IMPLICATION` / `INTRODUCE_BEARER` / `RETRACT_IMPLICATION`. Off by default. |

Turns recorded before 0.11.0 carry the hash but no label; the hashes
above identify them. `phase_b` is still a full copy of the 2026-06-10
Elenchus text plus its extra acts; it is off by default, never used in
the study, and did not get THE TEXT section or the acts-in-words rule.

### Why acts in words (`elenchus/2026-12-13`)

Up to `elenchus/2026-10-07` the prompt told the opponent that a button
press has already changed the state and that it must **not** emit
`ACCEPT_TENSION`, `CONTEST_TENSION` or `RETRACT` for it. The model read
that rule as covering acceptances typed in the conversation as well:
a plain "Yes, I accept T2" was recorded, but an acceptance worked into
a longer answer often was not, and the reply told the respondent it had
been — "T1 stands as a material implication", "I1 now records…" — or
deferred to the button ("I'll record that as the decision when the
button registers it"). The tension then stayed open, and stayed the
focal one, while the respondent had been told it was settled. Found in
the rehearsals with the study's model (claude-opus-4-8, December 2026):
typed acceptances, 8 recorded and 3 or 4 not; a test on the AWS machine
showed the same.

Measured by replaying the recorded turns exactly as they were sent
(`turn_log.messages_sent`), five times each, with the answer format:

| What the respondent typed | `2026-10-07` | `2026-12-13` |
| --- | --- | --- |
| "I accept T3 as sound, but…" | 3 of 5 | 5 of 5 |
| "On T1, I'll own it as an implication" | 0 of 5 (9 of 10 replies, with and without the format, said it was accepted) | 5 of 5 |
| "Yes, retire T1" (after the opponent asked whether to retire it, its premise refined away) | 0 of 5, not claimed | 5 of 5, as an acceptance |
| "Yes, I accept the consequence fully" | 5 of 5 | 5 of 5 |
| "Yes, I accept it — T2's conclusion is true" | 5 of 5 | 5 of 5 |
| Concedes the point (soil taxonomy) | 5 of 5 | 5 of 5 |
| Concedes the closing line (biomes) | 4 of 5 | 4 of 5 (the fifth accepted T1, left open by the lost "retire") |
| "I accept the cost" (a contest) | 3 of 5 | 3 of 3 |

And three controls, three times each under the new text: a **button**
acceptance (the follow-up message with its UI note) — never re-issued,
never "already done"; "**Let me think about that**" with a tension open —
nothing recorded, and the reply said the tension was still open and the
choice theirs; "I should dismiss T1 **once I revise the sentence, not
before**" — nothing recorded ("I'll not record it for you until you
do"). No reply under the new text called a tension accepted that it had
not recorded. Every reply was held to the format and ended normally. The
revision adds about 330 input tokens a turn; output length and time per
turn as before.

**Retiring a tension** whose premise the respondent has refined away is
now recorded as an acceptance: the inference stands as a material
implication, and the respondent has answered it by revising a premise.
That is how the opponent reads it; the protocol has no act of its own
for "dissolved".

## Revising a prompt

A prompt changes only through a release. The steps:

1. Edit the family's file. Set `version` to `family/YYYY-MM-DD` (the
   date of the revision), update `date`, and write `changed` as the one
   or two lines a reader of this page will want.
2. Run the suite. `tests/test_prompts.py` pins each family's label and
   hash and fails until its pins are updated to the new values — that is
   the point: a prompt never changes without the pins, this page and the
   changelog changing with it.
3. Add a row to the table above (keep the old rows: sessions recorded
   under them exist) and a line to the changelog.
4. Release. The next server start logs the new label and hash, and every
   turn from then on records them.

**A registered study's prompt does not change.** Once a study's
allocation seed is set, the prompt its sessions run under is the one its
registration cites; a revision after that point is a protocol deviation
to be reported as such, not a routine release. Tune before the seed is
set, on a development instance or a development study.

## Trying a revision without a release

A development instance can run a candidate prompt from outside the
package: set `ELENCHUS_PROMPT_DIR` to a directory holding files with the
same names and header format, and the server reads those instead. Each
turn then records the candidate's label and hash, so the sessions used to
judge it say which wording they ran under, and the System tab says an
override is in force.

The override is **refused on an instance that carries a registered
study** — one whose configuration has an allocation seed. At startup the
server logs the refusal at ERROR and runs the packaged prompts; nothing
else changes. A study instance therefore cannot be made to run an
untracked prompt by an environment variable, and a tuning run cannot
leak into a study by a copied service file.
