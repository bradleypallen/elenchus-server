# Running a Study

Elenchus ships a complete harness for the Sloan Foundation-funded
human-subjects study (Alfred P. Sloan Foundation grant G-2026-79650 to the
Alliance for Data Science and AI):
setting a study up, enrolling participants, running their sessions under
one of two conditions, capturing everything needed for later analysis,
collecting questionnaires, having a blinded expert panel rate what
participants wrote, and exporting an analysis-ready, pseudonymized
dataset.

This guide explains **how the study works and why it is built the way it
is**. If you are the person running sessions and want click-by-click
instructions, use the [Study Runbook](study-runbook.md).

It assumes the server is already deployed ([Deployment](deployment.md))
and an admin has given you a `researcher` account
([Administration](administration.md)).

> **Ethics first.** A live study with real participants processes personal
> data — it must clear your institution's DPO / ethics review before
> launch. For mechanics, training and dress rehearsals, use synthetic data
> only (`elenchus sim`, or a throwaway study with test names). See the
> [pre-study checklist](#pre-study-checklist).

## The design in one page

Each participant is given a **topic** — a named area of their field's
conceptual vocabulary — and about sixty minutes with an LLM to **write a
short introduction to it**: the kind a well-informed colleague would want
to read before working in the area. Two or three paragraphs, in their own
words, with no preparation and no reference material. The brief names
the four things the text will be rated on — coverage, correctness,
concision and whether its reasoning holds together — which are the
panel's four dimensions (below).

They do this **twice**, in two sessions at least a couple of days apart —
once in each **condition**, on a **different topic** each time:

| Condition | What the LLM is |
|---|---|
| `baseline` | An ordinary chat assistant. The participant asks, directs, and keeps what is useful. |
| `elenchus` | A Socratic *opponent*. As the participant states a position, the system reads it as explicit commitments and denials and proposes **tensions** — places where two things they have said may not both hold — which they accept, refine, or contest. |

(Outside a study, a dialectic is worked on in the Elenchus condition's
screen too, without the tutorial, the timer and the end.)

The writing pane, the task wording and the timer are identical in both,
and so is the shape of the task: **the participant's first draft is the
positum.** The task opens on the editor with the conversation locked;
once a first draft exists (fifty words or three sentences) the
participant presses *Begin dialogue* and the draft is sent as the
opening of the conversation — the opponent extracts the initial
position from it, the assistant reads it. The text stays open for the
whole session, and every later turn carries it as it stands, so the
conversation is about the introduction being written. The AI reads the
text **when something is sent, and only then**; once the text differs
from what it last read, a *Send my changes* button appears under the
editor, which sends the edit by itself, without a message having to be
typed. Pressing *Finish session* with changes the AI has not read says so
first, and lets them finish. In the Elenchus condition the text is the authoritative
statement of the position: a claim added to the draft is a commitment,
one removed a retraction, and the opponent may raise tensions within the
draft and between the draft and what was said. A line under each reply
says what was recorded from the text (*From your text: 2 claims added, 1
withdrawn*); the baseline keeps no position and shows none. The opponent
never writes
prose for the participant; the baseline assistant helps with the text as
an assistant would, drafting included — that is the comparator. The
design and its reasons are in
[design-notes/text-as-positum.md](https://github.com/bradleypallen/elenchus-server/blob/main/design-notes/text-as-positum.md).

A blinded panel of domain experts then rates each **text**, on its own
merits, for coverage, correctness, concision, and whether the reasoning
holds together. Formal analysis of *how* each text came about — the
dialectical state, NMMS derivability, translation to RDF — happens
**offline**, from the data captured during the sessions. That is why the
platform records far more than the text ([what is captured](#5-what-is-captured)).

> **Phase B stays off.** The study runs with the
> `{COMMIT, DENY, ACCEPT_TENSION, CONTEST_TENSION, RETRACT, REFINE}`
> vocabulary only. Leave `ELENCHUS_ENABLE_PHASE_B` unset (the default).
> `/healthz` reports `phase_b_enabled:false` — alert on it.

## 1. Set the study up

A study is set up once: its **two topics** (A and B) and the **minimum
gap** between a participant's two sessions. In the dashboard: **STUDY →
Study → Setup**. Or:

```bash
curl -sf -b cookies.txt -X PUT \
  https://elenchus.example.edu/api/admin/study/PILOT/config \
  -H 'Content-Type: application/json' \
  -d '{"topic_a_title":"Occurrence and its relatives in Darwin Core",
       "topic_a_brief":"Define Occurrence, Organism, Event and MaterialSample; say what distinguishes an Occurrence from the Organism it records.",
       "topic_b_title":"Taxon names and taxon concepts",
       "topic_b_brief":"Distinguish a name, a taxon concept and a usage.",
       "min_gap_hours":48}'
```

Each topic has a **title** (shown to the participant, and the name the
Elenchus opponent sees as the dialectic's topic) and a **brief** (one or
two sentences of framing). Good topics have a handful of genuinely
interrelated core concepts and at least one contested boundary; the two
should be of comparable difficulty and not overlap.

Topic wording is **copied onto a participant's links when they are
enrolled**. Editing a topic later changes future enrollments only — a
participant already holding links keeps the wording they were issued. The
gap, by contrast, is read at the moment a second link is opened.

### The designated model

A study runs on **one fixed model identifier** — no floating alias, no
preview model. In **Study → Model and probe set**, enter the identifier
and press **Designate** (the page offers the one the application is set
to). From then on the line at the top of that card says whether the
designated model is **active**, which takes three things at once:

1. a model is designated;
2. the application is set to exactly that identifier (an administrator
   sets the model in Settings, the gear icon);
3. the provider, asked since, reported exactly that identifier. **Check
   now** asks it with one minimal call; a probe run (below) counts too.

If the provider answers a name under a *different* identifier, the name
is a floating alias — the version behind it can move — and the line says
so: designate the identifier the provider reports, and set the
application to it. Changing a study's designated model afterwards is a
documented protocol event: the page asks why, and keeps every
designation with its reason.

During sessions the platform watches every call. A call in a study
session that the provider reports under another identifier logs a
`model_mismatch` deviation on that session (once per identifier), shows
**MODEL DIFFERS** in red on the session's row, and raises an alert — as
does a session *opened* while the application is set to another model.
Nothing is stopped: postponing, or ending a session before its task
starts, is the administrator's decision under the session protocol.

### The probe set

Drift monitoring uses a **probe set**: a fixed list of *commitment sets*
that is put to the Elenchus opponent before each allocation block, to see
whether its behaviour has moved. The study team writes the set as a JSON
file and uploads it in the same card ([an example to practise
with](probe-set-example.json) — not a study's):

```json
{
  "name": "Probe set v1",
  "message": "That is my position so far.",
  "baseline_runs": 10,
  "drift_sds": 2,
  "items": [
    {"key": "tides-01", "topic": "Kinds of tides",
     "commitments": ["Every coast has two high tides a day.", "…"],
     "denials": ["…"],
     "expect_tension": true}
  ]
}
```

Each item is a position — commitments, and optionally denials — and says
whether a tension is expected in it: `true` for a set with an incoherence
in it, `false` for a **control**, a set that hangs together. `message` is
what the respondent says on each item (optional); `baseline_runs` and
`drift_sds` are the study's own figures (10 and 2 if left out).

A **run** presents every item to the opponent exactly as a session would
— the position already on the board, the study's prompt and sampling
parameters, the application's model — one item at a time, on scratch
bases that are thrown away, and keeps what came back verbatim. It takes a
few minutes and each call is in the Costs tab under *Probe-set runs*.
Three kinds: a **baseline run**; the run **before block N**; an **extra**
run (a trial, or a comparison on another model — the only kind that may
be made when the application is not set to the designated model).

Two rates are computed over the items that returned an answer:

| Rate | How it is computed |
|---|---|
| Tension-proposal rate | items on which the opponent proposed at least one tension ÷ items |
| Spurious-contradiction rate | controls on which it proposed at least one ÷ controls |

> **These two definitions are the platform's reading.** The study's
> registration names the two rates and no more. The opponent proposes a
> tension whenever it sees an inference worth testing, so on a real model
> a control can draw one that is a probe rather than a claimed
> contradiction — and is counted here as spurious. What matters for drift
> is that the rates are computed the same way every time; and every
> item's result is kept whole (the tensions with their premises and
> conclusions, the raw output), in the application and in the export, so
> the rates can be recomputed under another definition.

The **baseline** is the completed baseline runs for the current probe
set and designated model. Once it has its planned number of runs, each
later run is **flagged** when either rate is more than `drift_sds`
baseline standard deviations from the baseline mean. A flag raises an
alert and shows on the run and on the block; it calls for documentation
and review and changes nothing else. Replacing the probe set starts the
baseline again — runs keep the set they were made with.

**The platform makes a block's run itself**: when a participant is
scheduled for session 1 (or, without a seed, enrolled) and their block
has had no completed run, the run starts in the background — and if no
run is needed but the designated model has not been verified since
something changed, the provider is asked which model answers. Nothing is
started while the application is set to another model. **Run the
baseline** makes all the planned baseline runs from one press, stopping
if one does not complete.

The roster shows, for every participant whose order has been revealed,
their **block** (participants 1–4 are block 1, 5–8 block 2, …; someone
placed by hand is in none) and whether that block has had its run. The
session protocol's check before a first session — *the designated model
is active, and the pre-block probe run was completed* — is those two
lines.

## 2. Enroll participants

Enroll a **person**, not a session (**Study → Enroll participant**, or
`POST /api/admin/study/{study_id}/participants`). One step:

- gives them a code — `P01`, `P02`, … — that links their two sessions in
  the data;
- **allocates** which condition and which topic they meet first;
- issues **both** session links, each carrying its condition and topic.

### Consent

**No consent, no session.** A study that has a consent form does not
schedule a participant's first session, and does not open a session link
for the first time, until that participant has completed the form.

The form is the study team's own — the approved wording — uploaded as a
JSON file in **Study → Consent form** ([a practice example](consent-form-example.json)):

```json
{
  "version": "1.1",
  "date": "2026-12-09",
  "title": "The study's title, as on the form",
  "introduction": "Please tick each statement you agree with. …",
  "sections": [
    {"heading": "Required to take part",
     "statements": [
       {"key": "read_letter", "required": true,
        "text": "I have read the information letter dated … (version 1.1). …"}
     ]},
    {"heading": "Your choice: open publication",
     "text": "I agree that the material named in statement 8 may be published openly …",
     "statements": [
       {"key": "open_publication", "required": false, "use": "open_publication",
        "text": "My two finished texts, the transcripts …"},
       {"key": "interview_quotations", "required": false, "use": "interview_quotations",
        "text": "… short anonymised quotations from my interview …"}
     ],
     "note": "I understand that … openly published data cannot be recalled."}
  ],
  "researcher_statement": "I have informed the participant about the study …",
  "contact": "Questions about the study: …"
}
```

Statements are numbered in the order they appear. Each is `required` (it
must be ticked to take part) or a choice. A choice the platform acts on
carries a `use`: `open_publication`, `interview_quotations` or
`future_contact`. `version` and `date` are the form's own, and are stored
with every consent given under it. Uploading a new version does not touch
consents already given; anyone who completes the form afterwards gets the
new one.

The participant completes it on **their own page** — the one personal
link they are sent (see "The participant's link" below), which needs no
account and sets no session: the form, a tick per statement, and the
**typed name that stands for a signature**. What is stored: the form's
version, each answer, the name, and the time. Afterwards the page shows
what was agreed — the participant's copy, which they can print. (A
separate consent link, `/#consent=<token>`, is still made with each
request and still works; nobody needs to send it.)

On the roster, a participant's *consent* line says whether the form is in,
under which version, and what they chose. **Read the form** shows it
statement by statement — the session protocol's check that the required
statements are ticked — and lets whoever is signed in make the
**researcher's statement**, under their name. **Ask again** (with a
reason) is for a changed form or a changed answer: it sets the
participant's consent aside until they complete the form again, and keeps
what they gave before on record.

Consent records are read by the study's staff only and are **in no
export**. The export's `participants.json` carries, under each code,
whether consent was given, under which version and when, and the two
choices that govern release (`open_publication`, `interview_quotations`).

A study with no consent form is not gated, and neither is a hand-issued
test link, which has no participant behind it.

### The coverage checklist

"For each text, you complete a short checklist of points drawn from
published documentation on the topic" (the judges' letter). The checklist
is a file the study team prepares — a practice example is
[`coverage-checklist-example.json`](coverage-checklist-example.json):

```json
{
  "version": "1",
  "name": "Coverage checklist",
  "instructions": "For each point, say how far the text covers it.",
  "options": ["not covered", "partly covered", "covered"],
  "topics": {
    "A": {"points": [{"key": "cause", "text": "…"}]},
    "B": {"points": [{"key": "formation", "text": "…"}]}
  }
}
```

`topics` has exactly the keys `A` and `B` — the study's two topics as
lettered in its setup — each with at least one point (a `key` of
lower-case letters, digits or underscores, unique within the topic, and
the point's `text`). `options` is the list of answers, from least to most
covered: two to five labels, *not covered* / *covered* if left out.
`instructions` is shown to the judge above the points.

It is uploaded on the **Judging** tab (*upload the checklist*; in the
audit log), at any time before the pass below is opened.

**Judges do not see it while they rate.** A judge who has read the
checklist knows what "coverage" is supposed to mean, and the four ratings
— the study's primary outcome — would stop being independent of it. So
the checklist is **a pass of its own**:

1. Every judge rates and ranks their whole queue, with no checklist in
   sight. Assign every pair before the next step: in the real study,
   once, after data collection has ended.
2. When no more pairs will be assigned, a researcher presses **open the
   checklist pass** (`POST /api/admin/study/{id}/checklist/open-pass`).
   It is done once and cannot be undone; from then on **nothing more can
   be assigned** in the study. The To do list says when every judge's
   ratings are in.
3. Each judge whose queue is complete then has the checklist step: every
   text again, with the points of that text's topic — which topic a text
   is on is read from the participant's allocation, not from a title
   (`GET` / `POST /api/judge/checklists`; answers are point key → the
   index of the option). From that moment **that judge's ratings and
   rankings are locked** (409 `locked`). A judge still rating when the
   pass is opened sees nothing until their queue is done.
4. The guess at how each writer worked stays last: it opens when the
   checklist pass is done.

Every submission is kept and stamped with the checklist's version and
SHA-256; the newest counts. Replacing the checklist keeps the answers
already given but they no longer count, and the pass asks the new one.
*Panel progress* shows `checklists k / n` per judge, and the To do list
names a judge with texts still to do.

In the export, `text_judging.json` carries `coverage_checklists` (every
version, with its points) and, under each assignment, `checklists` (every
submission: version, SHA-256, topic, answers).

### The judges' consent form

Expert judges have their own information letter and consent form. The
form is a file of the same format with one more line —
`"audience": "judge"` — uploaded with the same control; a study has one
form per audience, and each is replaced only by a file for the same
audience. A choice on the judges' form can carry the `use`
`named_acknowledgement` (to be thanked by name). A practice example is
[`judge-consent-form-example.json`](judge-consent-form-example.json).

**A judge completes it in the application, signed in, before the first
pair**: in a study with a judges' form, that study's pairs are not in a
judge's queue — and cannot be opened, rated, ranked or guessed at — until
the judge's form is in. Nothing is sent. *Panel progress* on the Judging
tab shows each judge's consent, the completed form (*read*) and *ask
again*. What is stored is what is stored for a participant: the form's
version, each answer, the typed name, the time. The export's
`text_judging.json` lists, for each judge's pseudonym, that consent was
given, under which version, and when — not the name, and not the choice
about being thanked by name.

### Counterbalancing

**Randomization.** With an **allocation seed** set on the study (once,
before the first enrollment, by a team member who will not administer
sessions), the platform fixes the whole allocation list from the seed —
permuted blocks of four, regenerable from the seed and checkable against
the list hash it reports — and keeps each participant's sequence hidden
from the session administrator until *Schedule session 1* reveals it and
issues the links. The seed never leaves the server through the API; the
export carries the seed's hash, the list's hash and each participant's
sequence letter (A–D), and the seed itself sits in the names-key side
file. Without a seed, enrollment draws the cell at once from the
platform's own random source and reveals it — the practice study.


Two things vary between participants and either can bias the comparison:
which *condition* comes first (practice and fatigue carry over), and which
*topic* is met in which condition (topics differ in difficulty however
carefully matched). Crossing them gives four cells. Participants are
allocated by **permuted-block randomization**: every consecutive block of
four enrollments contains each cell exactly once, in random order. The
cells therefore stay balanced at every point in recruitment, and the next
allocation can't be predicted. The roster shows the running count per
cell.

If someone drops out and you recruit a **replacement**, place them by hand
into the cell of the person they replace ("Place by hand"). Hand-placed
participants sit outside the blocks, so they don't disturb the balance of
the randomized sequence.

### The participant's link

Each participant has **one personal link**, made when they are enrolled
(*Copy their link* on their row): `/#p=<token>`. It is the only thing the
administrator sends, and it is sent once. It opens **a page of the
participant's own**, with no account and no sign-in:

- the **consent form**, in a study that has one, whenever their consent
  is not in — and their copy of it afterwards;
- **each of their two sessions, by number**, with a button to start it
  when it is open, to continue it when it is under way, and otherwise the
  reason it is not open: not scheduled yet, the consent form first,
  session 1 first, or the time from which it opens.

The page never shows a session's topic or condition — the participant
learns those when the session starts — nor the name they were enrolled
under or their code. The link never changes: asking for consent again
puts the form back on the same page. A participant enrolled before
release 0.21.0 has *Make their link* on their row instead.

### The session links

Behind each *Start* button is that session's own link, as before. Each is
**passwordless — the link is the credential**. The first click opens the
session. Clicking it again *while that session is still live* drops the
participant back where they were, so they can **resume from another
device or after closing the browser** — which is what *Continue* on their
page does. Once a session is finished the link stops working.

The **second session stays shut** until the first has ended *and* the
study's minimum gap has passed; the participant's page says from when.
(Resuming a second session already under way is never blocked.) If a
participant abandons their first session, close it from the roster
("Close as interrupted") — everything captured so far is kept — and their
second session can then open.

### The participant's review, and the open release

"Before anything of yours is released, we send you your own material. You
then have 14 days to ask us to remove passages or to withhold any item
entirely" (the information letter).

**The review opens by itself when a participant's last session ends** —
completed, or closed as interrupted — if they ticked the consent form's
`open_publication` statement and have not withdrawn; it also opens when
such a consent arrives after their sessions. It closes 14 days later, and
that date never moves. Nobody on the team does anything: session 2's last
screen says so, and the participant's own page (their one link) has
*Your material* from then on — each finished text, each session's
exchanges with the model, and, from the structured session, the record of
claims and tensions and its **move log** (every claim, denial, retraction
and tension in the order it happened: the data management plan publishes
the record "with its move log") — cut into passages by the server
(sentences and lines; one passage per claim, tension or move). Striking a
claim out of the record strikes it out of the move log too. They can withhold any item whole and
strike out any passage by clicking it; each save is a new row
(`material_review_choices`), the newest counts, and saving stops when the
window closes. *I have finished* makes their material releasable without
waiting.

The roster's *release* line shows where each review stands — *in their
review until …*, *they have finished*, *review over* — and how many items
and passages are affected; never which, never content. Someone who
finished before reviews existed shows *has not opened* with **Open their
review**, and is on the To do list.

**The open release** (admin only — *Open release* on the Study tab, or
`POST /api/admin/study/{id}/release`) writes
`release-{study}-{time}.tar.gz` beside the exports. It is **not** the
study export, which is the team's own analysis set and is never
published. It holds:

| File | What |
|---|---|
| `manifest.json` | What the archive holds and what it does not: whose material is in it, whose review is still open and until when (`complete: false` — a release built early is partial and says so), how many did not agree or withdrew, how many items were withheld and passages removed |
| `participants.json` | Code, allocated sequence, whether they withdrew, whether their material is included, their **screening answers**, and for each session its period, condition, topic letter, **date** (the day, not the time) and whether it was completed. Never the name. For a participant whose data was erased: the code, the sequence and the fact only |
| `ratings.json` | **For every participant**: per text, each judge's latest ratings, justifications, coverage-checklist answers and guess; per pair, the ranking. Judges as `J-…` |
| `questionnaires.json` | **For every participant**: their questionnaire answers, with the five comparative ones after session 2 (`eeq_c`: the number of the session chosen, `0` for no difference) |
| `material/{code}/session-{n}/` | `text.txt`, `transcript.json`, and for the structured session `record.json` and `moves.json` (the move log) — **only** for participants who agreed to open publication, have not withdrawn, and whose review is over; less what they withheld, with removed passages replaced by `[removed at the participant's request]` |

**The archive is what participants allowed — not yet what is deposited.**
The data management plan publishes *de-identified* transcripts, with a
README and a codebook; the de-identification pipeline is kept outside the
application, and this archive is its input (`manifest.json` →
`deposit_ready: false`).

An item whose passages no longer match what the participant marked is
left out whole and listed in the manifest (`items_left_out_for_mismatch`)
— a mismatch never releases more than was agreed. Building a release and
every download of one are in the audit log; an erasure removes the
releases held on the server, like the exports.

### The protocol log, and the release each session ran under

"An append-only deviations log will record protocol deviations,
withdrawals and data requests from the first pilot session" (the data
management plan). The Study tab's **Protocol log** is that log, read from
three places: each session's deviations (logged on the session's row),
the withdrawals, and entries made in the box itself for what neither can
hold — a deviation not tied to one session, or someone asking to see or
correct what is held about them (`GET` / `POST
/api/admin/study/{id}/protocol-log`; `kind` = `deviation` /
`data_request` / `other`, an optional participant code, the day, a
sentence). Entries are never edited or removed, and carry codes, never
names. In the export: `protocol_log.json`, beside `deviations.json` and
`withdrawals.json`.

"Each session record will carry … the application release tag": the
release in force is recorded when a session opens and whenever its state
changes (`session_releases`), so a session that spans an upgrade shows
both. In the export: `session.json` → `releases`.

### Withdrawal

Anyone may stop at any time, and may ask for their data to be deleted at
any time before open publication. The roster's **withdraw…** records one
of two things (`POST …/participants/{id}/withdraw`, body `data`,
`asked_on`, `note`, and for an erasure `confirm`):

- **`kept`** (researcher or admin) — the participant is leaving and what
  was collected stays. A live session is closed as `interrupted`,
  unopened session links are voided, nothing more can be scheduled, and
  the to-do list stops asking for anything of theirs.
- **`erased`** (admin only, with the participant's code typed out) —
  all of that, and then everything their sessions produced is removed:
  the per-session databases (dialogue, drafts, capture logs), the content
  of the submitted texts, questionnaire answers, session-log entries,
  deviations and clock records, the interview transcript's text, and the
  enrolment name and screening answers. **Kept:** the participant row
  with its code and allocated cell (the randomization record), the
  consent record, session and link rows as tombstones, the cost rows, the
  log — and **the panel's ratings, justifications, rankings and guesses
  about their texts**, which are the judges' work: each text keeps its
  row (condition, topic, length) without its content, a pair no judge had
  begun is taken out of the queues, and no judge is shown the pair again. The study's export archives
  held on the server are deleted with it — they were made before.

A judge is withdrawn from *Panel progress* in the same two ways
(`POST …/judges/{id}/withdraw`; an erasure removes their ratings,
justifications, rankings, guesses and assignments in the study, typed
confirmation: their display name).

Every withdrawal is a row in the study's log (`GET …/withdrawals`, the
*Withdrawals* box): who by code, kept or erased, the day they asked, who
recorded it, and — for an erasure — how many records of each kind went
and how many days after the request. An erasure is logged **before** it
starts; one that did not finish shows as such, raises an urgent to-do
item, and completes when run again. The box also says what the
application cannot reach: who downloaded an export earlier (from the
audit log), and whether the backup retention keeps the 30-day promise.

In the export: `participants.json` → `withdrawn` (`data`, `asked_on`,
`recorded_at_utc`, or null), `withdrawals.json` (the flow, with the
counts; the note stays on the server), and no session directory for an
erased participant — while `text_judging.json` still carries the panel's
ratings of their texts under their code.

## 3. The participant's session

Participants are routed entirely by **session state** (not browser
storage), so the flow is safe on a shared machine and they never see the
home screen.

| State | What the participant sees | Advances on |
|---|---|---|
| `briefing` | What the session involves | "Begin tutorial" |
| `tutorial` | The real interface — dialogue plus writing pane — on a throwaway practice topic | "Start the main task" |
| `active` | The main task: their topic, the dialogue, the writing pane, the clock | "Finish session" (submits the text) |
| `post_session` | Confirmation that the text is in | "Continue to questionnaires" |
| `surveyed` | The questionnaires, one after another | final submit |
| `complete` | "Thank you" | — |
| `expired` / `interrupted` | "Session ended — contact the researcher" | terminal |

**The writing pane** sits beside the dialogue throughout the tutorial and
the task. It shows the topic, the brief and the standing instruction, and
holds an editor that **saves automatically**; a reload, or resuming on
another device, restores the draft. Until the first draft has opened the
dialogue the pane says so, counts words and sentences against the
minimum, and carries the *Begin dialogue* button (the tutorial's minimum
is lower: twenty words or two sentences). The draft sent to the model on
each turn is the draft as last saved, and a turn saves first.

**The clock ends the task.** It shows time on the task against the task's
length and warns ten minutes before the end; at the length the text is
submitted as it stands and the session moves on, whether or not the
participant pressed *Finish* (the clock is the server's, so a closed
laptop changes nothing). The length is **the study's own** — *Length of
the main task* in the study's setup (leave it empty for the server's
default: `ELENCHUS_TASK_MINUTES`, else 60). That is how a `TRAINING`
study runs a five-minute task beside the real study's sixty, with nobody
touching the server. Set it before the first participant starts; it is
recorded in the export's `study_config.json`, and every change is logged.

**The administrator can pause the clock, and give back time that was
lost** — the session protocol's two rules. *Pause clock* on the session's
row in the Study tab stops it: the participant's screen says *Session
paused* within a few seconds, the task takes no turn and cannot be
finished, and the time is never up while the pause lasts; *Resume clock*
starts it again and stores the pause's length. *Give back time* steps the
clock back by the minutes a technical failure or interruption cost —
under half the task in all, as the protocol has it — and logs a
deviation with the length and cause in the same act. **Time on the task**
is therefore the time since the task began, less the pauses, less the
time given back; that is the figure on the participant's clock, on the
administrator's, and stored with the submitted text
(`active_elapsed_seconds`).

**Finishing submits the text.** An empty text can't be submitted, a very
short one asks for confirmation, and there is no route to the
questionnaires that skips the text — so every finished session has
something for the panel to rate. The first submission stands.

## 4. Questionnaires

After the task, the participant completes four instruments, **in the
order the session protocol gives** — the order of this table
(`questionnaires.ORDER`). `instrument_version` is stamped on every
submission so the export reproduces exactly what they saw; version `3`
is this order with the comparative questions after session 2, version `2`
the same without them, and version `1` (before 0.18.0) ran NASA-TLX, SUS,
Trust, EEQ.

| Instrument | What it measures | Scale |
|---|---|---|
| `nasa_tlx` | Task load (6 dimensions) | 0–100 (steps of 5) |
| `eeq` | Epistemic Experience — ownership, articulation, challenge (8 items) | 1–7 |
| `tias` | Trust in Automated Systems (12 items) | 1–7 |
| `sus` | System Usability Scale (10 items) | 1–5 |
| `eeq_c` | **After session 2 only**: five questions comparing the two sessions, one each on agency, novelty, traceability, completeness and flow | Session 1 / Session 2 / No difference |

The comparative questions take under a minute and need nothing from the
administrator: the page asks them by itself when the session is a
participant's second and their first ended with a submitted text (never on
a hand-issued link). An answer is stored as the number of the session
chosen, `0` for no difference; which form of interaction that session had
is in the allocation, not in the answer. They stand in the order of the
interview questions they belong to, and **the participant's last page keeps
the answers in view**, so that the interviewer can start from them.

Submissions are validated strictly (every item present, in range, no
extras) and rejected whole on any error. The EEQ is custom to this study;
**review and sign off its wording before launch** — see the
[EEQ review packet](eeq-review.md) — and bump `INSTRUMENT_VERSION` on any
reword.

## 5. What is captured

Because the formal analysis is done offline, **anything not recorded
during a session cannot be recovered afterwards.** Each session records:

- **The text**: the submitted version, *and* every distinct autosaved
  draft with its timestamp — so the text's growth can be set against the
  dialogue.
- **Editor events**: pastes (by **length and time only — never content**),
  each soft time warning shown, and each time *Finish* said that the AI
  had not read the latest text (`unread_text_warning`, with `finished` 1
  if the participant went on and 0 if they went back).
- **Every exchange with the LLM**, in both conditions: the participant's
  message, exactly what the LLM was shown, its **verbatim** output, which
  parse-recovery path was used, the dialectical state before and after,
  the system prompt's name, [version label and hash](prompts.md), and
  model / latency / tokens.
  Exchanges whose LLM call *failed* are recorded too. A turn sent with
  *Send my changes* has `action_context.action` = `revise`, so it can be
  told from one the participant typed.
- **Every change to the position**: commits, denials, retractions,
  refinements, tensions proposed / accepted / contested — each with its
  time, the turn that caused it, whether it came from the opponent or a
  button in the interface, what it overwrote, and whether it was applied,
  a no-op, or dropped.
- Session lifecycle, questionnaires, and usage / integrity metrics.

The integrity report's `capture.uncaptured_assistant_turns` should be `0`
for every study session; anything else means an exchange is missing from
the log. Its `capture.opponent_replies` says how each of the opponent's
replies was read: `structured`, `recovered` (the structure found inside
other text — nothing lost) and `prose_only`, with the turn numbers. A
prose-only turn recorded no claims and no tensions and showed the
respondent none, so on that turn the Elenchus condition's treatment was
not delivered; each one is also an item on the roster's to-do list as
it happens (`reply_structure.py`).

Its `capture.text` sets the text beside the dialogue, in both conditions:
`turns_with_changed_text`, how many of them were the change sent alone
(`changes_sent_alone`), and `submitted_text_read_by_model` — whether the
AI had read the text as it was handed in. Where that is `false` (they
finished anyway, or the clock ended the task) the last changes were never
discussed, and in the Elenchus condition the recorded position can differ
from the submitted text: compare the last `submit` or `timeout` row of
`text_snapshots.json` with the one the last answered turn names
(`draft_snapshot_id`). A `positum` snapshot whose turn failed opened
nothing; the one that opened the dialogue is the one the first answered
turn names.

## 6. Blinded rating

The panel judges **pairs**: a participant's two texts, one from each
session, presented as *Text A* and *Text B*.

1. An **admin** creates the judges' accounts (Invites tab, kind `judge`).
   A researcher can assign work to judges but not create them.
2. The researcher opens **STUDY → Judging**, picks a judge, and presses
   **Assign all complete pairs**. A pair exists once both of a
   participant's texts are in; it is safe to press again as more complete
   — only pairs the judge doesn't already have are added. Assign every
   pair to every judge for inter-rater reliability.
3. Each **judge** logs in (email + password) to a queue of pairs **in
   their own random order**, each pair with **its own A/B labelling** for
   that judge. For each text they see the topic the writer was given, its
   brief, and the text — and **nothing about the condition, the
   participant, the session, or even the text's id**. They rate each text
   1–7 on:

   > Coverage · Correctness · Concision · Reasoning holds together

   with a **one-sentence justification per dimension** (required), and
   then say **which of the two** is the better introduction to its topic.
4. Only when every pair in their queue is rated and ranked does the
   **guessing pass** open: for each text, which way of working produced
   it, with a confidence. If the panel guesses at chance, blinding held.
   It comes last so the guess can't colour the ratings.

A judge may reopen a pair and revise anything; every submission is kept
and the newest counts. The rubric is versioned (`text_judging.py`,
currently `2`) and its version is stamped on every rating, ranking and
guess — **don't change its wording mid-study**, and bump `RUBRIC_VERSION`
if you change it between studies.

Researchers deliberately can't rate, and the researcher's view of
submitted texts is metadata only: reading the texts is the panel's job.

## 7. Export the data

When the study is done — or at any point, for a progress snapshot — export
it (**Study → Export**, or `POST /api/admin/study/{study_id}/export`).
This writes two things:

- **The archive** — `$ELENCHUS_DATA/exports/study-{id}-{ts}.tar.gz`:

  | File | Contents |
  |---|---|
  | `manifest.json` | What was exported, and any sessions that failed |
  | `study_config.json` | The study's topics and gap |
  | `allocation.json` | The seed's hash, the list's hash, planned N, who set the seed, and each participant's sequence letter |
  | `participants.json` | Codes, allocations, sequence letters, screening covariates, and each participant's `consent` (given or not, form version, when, and the two release choices) — **no names** |
  | `consent_forms.json` | The consent forms as uploaded — the wording each `consent.form_version` refers to. Not the consent records. |
  | `model.json` | The study's designated model, every designation (a change with its reason) and every model check |
  | `probes.json` | Each probe set as uploaded, and each run with its two rates, its flag, the prompt and model in force, and what every commitment set returned |
  | `deviations.json` | Every protocol deviation logged, with who logged it (pseudonymized; the platform itself for a task ended by the clock), when, and its length in `minutes` where it has one |
  | `text_judging.json` | **Unblinded** analysis set: each text's condition / participant / period beside every judge's ratings (full revision history), plus the rubric wording |
  | `sessions/<id>-<condition>/` | One directory per session: |
  | &nbsp;&nbsp;`session.json` | Lifecycle, topic, `participant_code`, `period`, allocation |
  | &nbsp;&nbsp;`text.json`, `text_snapshots.json`, `editor_events.json` | The submitted text (its `active_elapsed_seconds` is time on the task), its draft history, pastes and warnings |
  | &nbsp;&nbsp;`clock.json` | Every pause of the task clock (start, end, seconds, note) and every amount of time given back (seconds, cause, the deviation logged with it), with the totals |
  | &nbsp;&nbsp;`session_log.json` | The administrator's log of the session: whether consent was confirmed aloud, anything the participant said, the model identifiers as they stood — every entry, the newest last, with the wording of the two questions |
  | &nbsp;&nbsp;`turn_log.json`, `state_events.json` | The capture log |
  | &nbsp;&nbsp;`state.json`, `transcript.json` | Final dialectical state and the conversation |
  | &nbsp;&nbsp;`surveys.json`, `integrity.json` | Questionnaires; usage and content metrics |
  | &nbsp;&nbsp;`base/` | A DuckDB dump of the session's own database |

  Times: the capture log's `at_utc` fields are UTC. Other `*_at` fields
  are naive timestamps in the **server's** time zone, which the manifest
  records as `server_timezone` — run the server in UTC and the question
  never arises.

  People appear only as opaque IDs (`P-001`, `J-001`, `R-001`) and
  participant codes (`P01`). A participant's two sessions have different
  per-session IDs **by design**; `participant_code` is what links them.
  No names, no emails, no session links.

- **The pseudonym map** — `…​.pseudonyms.json`, written *next to* the
  archive, **never inside it**. It links opaque IDs to accounts and
  participant codes to the names you enrolled them under.

> **Keep these apart.** The pseudonym map stays with your
> participant-tracking records and must be **excluded from any public
> deposit** (Zenodo, OSF). The archive alone is safe to share/deposit.

**Downloading.** In the Study tab, *downloads* beside a study lists every
export made for it, newest first. The archive is a link any researcher can
download (`GET /api/admin/study/{id}/exports/{name}`). The pseudonym map
is a **separate link that only an admin sees** (`…/{name}/pseudonyms`); it
asks before downloading. Making an export, each download of an archive,
each download of the pseudonym map and each opening of the roster (where
names sit beside codes) is entered in the **audit log** — the System
tab, [The audit log](administration.md#the-audit-log).
Exports also stay on the server, under `{data_dir}/exports/`. Individual
session failures are recorded in the manifest, not fatal.

**Interview transcripts are not in the export.** Where a study interviews
its participants, an admin uploads each transcript's text on the
participant's *interview* line in the Study tab (the audio stays on the
interviewer's device and is deleted there; the upload records the
confirmation). A transcript can identify the person, so it is downloaded
one at a time by an admin, each download entered in the audit log — see
[The interview transcript](study-runbook.md#the-interview-transcript).

## Pre-study checklist

Run before the first real participant (full version in [Operations
Runbook §10](OPERATIONS.md)):

- [ ] `elenchus sim` (scripted) passes end-to-end through every role —
      setup, enrollment, both sessions per participant, the panel — including
      the access probes (tenant isolation, single-use links, the early
      second link, no task exit without a text, judge-view blinding).
- [ ] `elenchus sim --driver llm` dress rehearsal against the production
      model: participants and judges complete, cost and p95 latency look
      sane, the panel's condition-guess accuracy is near chance.
- [ ] `RUN_UI_E2E=1 pytest tests/e2e/` passes (real browser).
- [ ] `/healthz` → `llm_configured:true`, `phase_b_enabled:false`.
- [ ] The study's **consent form** is uploaded in its approved wording,
      and a test participant's session link refuses until their form is in.
- [ ] The study's **designated model** shows *active*, the **probe set**
      is uploaded, and its baseline has its planned runs (Study → Model
      and probe set).
- [ ] A test participant walks `briefing → tutorial → active`, writes,
      reloads (draft restored, clock continues), finishes; their second
      link refuses until the gap has passed.
- [ ] A test judge rates a text; the export's `text_judging.json` shows it.
- [ ] After any upgrade, a browser that had the old version loads the new
      one on its next visit (the service worker fetches the page
      network-first; verify in Chrome and Safari).
- [ ] Invite + alert emails actually arrive (`EMAIL_BACKEND=smtp`).
- [ ] The scheduled backup has run, is encrypted and has been copied off
      the server (System tab), and `elenchus restore --verify-only` reads
      the copy with the key from where it is kept.
- [ ] Topics, the baseline prompt, the task instruction, the rubric
      wording and the EEQ wording reviewed and signed off
      ([EEQ packet](eeq-review.md)).
- [ ] DPO / ethics approval in hand for a live launch.

## Retired: structured reports and paired judging

An earlier design had the LLM distil each session into a uniform
structured report and judges compare matched `elenchus` / `baseline`
report *pairs*. The pilot does not use it — the judged artifact has to be
the participant's own words — and in 0.12.0 its routes, interface and
export files were removed: generating a report sent a participant's
dialogue to the model at a researcher's request, which is a staff read of
study content outside the export and so outside the
[access policy](data-access.md). The tables of platform migration 6 stay
in the schema (migrations are forward-only) but nothing writes to them;
an export from before 0.12.0 may still carry a `judging.json`.

## A worked study design

For a concrete example of designing a different study on top of this
harness — research question, positum, conditions, measures, and analysis —
see the (parked) [ARDS dialectical study design](ards-study-design.md).

## Study API reference

Researcher routes (admin or researcher):

| Method & path | Purpose |
|---|---|
| `GET /api/admin/study/configs` | Studies that have been set up |
| `PUT` / `GET /api/admin/study/{study_id}/config` | Set / read a study's topics and gap |
| `POST /api/admin/study/{study_id}/participants` | Enroll a person: allocate, issue both links |
| `GET /api/admin/study/{study_id}/participants` | Roster, session status, cell balance, and `todo` — what is waiting and on whom |
| `GET /api/admin/study/{study_id}/consent` · `POST …/consent/form` | The consent form and how many have given consent / upload the form (`content`: the file's text) |
| `GET /api/admin/study/{study_id}/participants/{id}/consent` · `POST …/consent/link` · `POST …/consent/researcher-statement` | A participant's completed form / make their consent link, or ask again (`reason`) / make the researcher's statement |
| `GET` / `POST /api/admin/study/{study_id}/checklist` · `POST …/checklist/open-pass` | The study's coverage checklist (version, points per topic, whether the pass is open) / upload it (`content`: the file's text) / open the checklist pass — once, when no more pairs will be assigned |
| `GET /api/admin/study/{study_id}/judges/{judge_id}/consent` · `POST …/consent/ask-again` | A judge's completed consent form in the study, with every earlier time they consented / set it aside (`reason`) so their queue asks again |
| `GET` / `POST /api/admin/study/{study_id}/protocol-log` | The study's one log — session deviations, withdrawals and its own entries, oldest first / add an entry (`kind`, `participant_code`, `happened_on`, `note`) |
| `GET` / `POST /api/admin/study/{study_id}/release` · `GET …/releases/{name}` | *(admin)* What an open release built now would hold, and those already built / build one / download one |
| `POST /api/admin/study/{study_id}/participants/{id}/review/open` | Open a participant's review of their own material when the platform could not (they finished before reviews existed) |
| `POST /api/admin/study/{study_id}/participants/{id}/withdraw` · `POST …/judges/{judge_id}/withdraw` · `GET …/withdrawals` | Record a withdrawal — `data` = `kept`, or `erased` (admin, with `confirm`) / the same for a judge / the study's withdrawal log, with earlier export downloads and the backup retention |
| `POST /api/admin/study/{study_id}/participants/{id}/page` | Make the personal link of a participant who has none (enrolled before 0.21.0); asked again it changes nothing |
| `GET`/`PUT /api/admin/study/{study_id}/model` | The designated model and whether it is active / designate one (`model`, and a `reason` to change it) |
| `POST /api/admin/study/{study_id}/model/check` | Ask the provider which model answers (one minimal call) |
| `GET /api/admin/study/{study_id}/probe` | The probe set, its baseline, its runs, which blocks have had theirs |
| `POST /api/admin/study/{study_id}/probe/set` | Upload the probe set (`content`: the file's text) |
| `POST /api/admin/study/{study_id}/probe/runs` · `GET …/{run_id}` | Start a run (`purpose` = `baseline` / `block` / `extra`, `block`; `count` for a baseline series) / one run with every item's result |
| `POST /api/admin/study/sessions/{session_id}/interrupt` | Close an abandoned session |
| `POST` / `GET` / `DELETE /api/admin/study/tokens[/{token}]` | Issue / list / void a single link (test links, one-offs) |
| `GET /api/admin/study/judges` | Judge accounts |
| `GET /api/admin/study/{study_id}/texts` | Submitted texts (metadata) and panel progress |
| `POST /api/admin/study/{study_id}/text-assignments` | Assign texts to a judge |
| `GET /api/admin/study/surveys` | Cohort questionnaire view |
| `POST /api/admin/study/{study_id}/export` | Export |

Participant routes:

| Method & path | Purpose |
|---|---|
| `GET` / `POST /api/participant/{token}/material` | A participant's own material for review before release, in passages, with their choices so far / save `withheld` (item keys), `removed` (item key → passage positions) and `finished`. Empty until their review has opened; refused once it has closed |
| `GET /api/participant/{token}` · `POST …/consent` | A participant's own page behind their one personal link: the consent form or their copy, and each session's state (`not_scheduled` / `needs_consent` / `waiting` / `ready` / `in_progress` / `done` / `unavailable`, with the session's link as `start` when there is something to do) / submit the consent form. No account, no session; never the topic, condition, name or code |
| `GET` / `POST /api/judge/checklists` | *(judge)* The checklist pass, open once the judge's queue is rated and ranked and the pass has been opened: each text with its topic's points and the judge's answers / answer one text (`pair_id`, `label`, `answers`) |
| `GET /api/judge/consent` · `POST /api/judge/consent/{form_id}` | *(judge)* The judges' consent forms still to complete, one per study the judge has work in, and their copies of those completed / submit one (`answers`, `typed_name`) |
| `GET` / `POST /api/consent/{token}` | The consent form behind a consent link / submit it (`answers`, `typed_name`). No account, no session |
| `POST /api/study/{token}` | Open (or resume) a session; `409` if a second link is opened early, or before the consent form is in |
| `GET /api/study/session` | Current session, topic, clock (time on the task; `paused`) — ends an overdue task |
| `GET /api/study/session/clock` | Where the clock stands — what the page asks every few seconds during the task; ends nothing |
| `POST /api/study/session/begin-tutorial` · `begin-task` | `briefing → tutorial → active` |
| `GET` / `PUT /api/study/session/text` | Load / autosave the draft |
| `POST /api/study/session/text/events` | Editor events (paste length, warning shown) |
| `POST /api/study/session/finish` | Submit the text; `active → post_session` |
| `POST /api/study/session/advance?to_state=` | Later transitions |
| `GET /api/study/instruments?session_id={id}` · `POST /api/study/session/{id}/survey` | Questionnaires |

Judge routes (admin or judge):

| Method & path | Purpose |
|---|---|
| `GET /api/judge/rubric` | The rubric |
| `GET /api/judge/texts` | The judge's queue |
| `GET /api/judge/texts/{assignment_id}` | One blinded text |
| `POST /api/judge/texts/{assignment_id}/rate` | Submit or revise a rating |
