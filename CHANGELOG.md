# Changelog

All notable changes to Elenchus are documented here. Format loosely
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.34.2] — 2026-12-29

### Changed

- **A topic of one's own no longer asks for an introduction.** The note
  above the text, and the words in the empty editor and message box, ask
  what you think, which may be an argument or an open question, and say
  what the AI does with it. A study session's wording, and what the AI is
  told, are unchanged.

### Fixed

- **The RECORDS button named the file with underscores** for a topic named
  outside the Latin alphabet. The download itself worked from 0.34.1.

## [0.34.1] — 2026-12-29

### Fixed

- **A topic with a "/" in its name was not reopened when the page was
  reloaded**; one landed on the home page. The browser now remembers the
  topic's number with its name.
- **A topic named outside the Latin alphabet could not be downloaded**, as
  a PDF or as records: the name was put in a header that holds Latin
  letters only.
- **A name too long to be a file name** gave a bare error and left a file
  behind, so that the name could not be tried again. It is refused with a
  sentence before anything is made: about 200 characters in English,
  fewer in an alphabet whose letters take more room.

## [0.34.0] — 2026-12-29

### Added

- **Every dialectic has a text, as a study session does.** A new topic
  opens on the screen of the study's Elenchus condition: a first draft
  (fifty words or three sentences) begins the dialogue, stays beside it,
  and is read by the AI at every turn, so a claim added to the text is
  one you make and a claim cut is one you withdraw. The requests to the
  model are the same as the study's, and no prompt has changed. The
  tutorial, the clock, the end and the questionnaires remain the study's.
  The separate *Your starting point* page is gone, and with it the empty
  conversation one found on leaving that page and coming back. A topic
  that began as a conversation, earlier or through the API, stays one.
  New routes: `GET`/`PUT /api/sessions/{id}/text`, `POST …/text/events`,
  `POST …/positum`, with their name-keyed twins, for the owner only.
- **The text goes where the dialectic goes**: the PDF, the owner's records
  (`text_snapshots.json`, `editor_events.json`), and an administrator's
  read-only view. Policy version 13 (docs/data-access.md) says so.

### Changed

- **Everyday words on the page in place of the protocol's.** Commitments
  and denials are *claims you make* and *claims you reject*, material
  implications are *what you agree follows*, the opponent is *the AI*;
  accepting and contesting are *Yes, that follows* and *No, it doesn't
  follow*. *Tension* stays, because the information letter, the consent
  form, the review page and the AI use it, and the page now says what it
  is: places where two things you have said may not both hold. What is
  sent to the model, stored, exported and reported keeps the formal terms
  (docs/guide.md has the table), and a button's message is shown in the
  conversation as it is stored.
- **A tension's card names the third way to answer it**: change your text
  (where there is none, withdraw or reword a claim). It also says that the
  tension stays until it is answered, as it always has.
- **A new session no longer opens with "Resumed dialectic"**, which the
  baseline condition showed as well. A session that is resumed says
  *Picking up where you left off*.
- **The answers to a tension are buttons with words**, under the claims they answer. They were an empty box and a
  cross, 8 pixels wide, named only on hover, and the cross was also the
  sign for retracting a claim.
- **A tension shows the opponent's reason for it**, which was stored but
  not shown, and says that its last claim is meant to follow from the
  others.

### Fixed

- **The home page's counts of claims and tensions were those of the last
  time the page was loaded**, and left out a tension waiting its turn. The
  list is now read whenever it is shown, and counts every open tension.
- **Labels that could hardly be read in the light theme**, which is the
  default: accents chosen for the dark background fell to between 1.3:1
  and 2.4:1. The light theme has darker ones, at least 4.5:1. A colour a
  person chose in Settings is kept.

## [0.33.0] — 2026-12-27

### Added

- **Five questions comparing the two sessions, after session 2** (the
  session protocol's comparative items, instrument `eeq_c`): one each on
  agency, novelty, traceability, completeness and flow, answered *Session
  1*, *Session 2* or *No difference*. The page asks them by itself after
  the four questionnaires, when the participant's first session ended with
  a text; the participant's last page keeps the answers in view, because
  the interview starts from them. Stored, exported and released with the
  other questionnaires; an answer is the number of the session chosen, `0`
  for no difference. The session log counts them.

### Changed

- `INSTRUMENT_VERSION` is `3` (the four questionnaires are unchanged), the
  study export's format `12` and the open release's `4`; both say how to
  read the comparative answers. `GET /api/study/instruments` takes an
  optional `session_id` and then gives what that session is given.

## [0.32.1] — 2026-12-27

### Fixed

- **An invitation opened where someone is already signed in** went to that
  account and said nothing. The page now names the account and offers to
  sign out of it and go on, or to stay. A link already used still opens the
  account.
- **The sign-up page never said that the email address is what you sign in
  with**, and a password manager saved the display name, so the next sign-in
  failed. The page shows the address, marked as the user name, right above
  the password (`GET /api/auth/invites/{token}` returns it as `email`), and
  the sign-in page says so when what was typed is not an address.
- **Capitals and spaces in the address no longer matter** when signing in or
  asking for a reset or login link. Mail still goes to the address on the
  account, and a second account whose address differs only in capitals is
  refused.
- **An error at every sign-in about a dialectic of another account** used in
  the same browser before. The page now forgets one it may not open.

## [0.32.0] — 2026-12-27

### Added

- **A participant can send an edit by itself.** The AI reads the text each
  time something is sent, and only then, which nothing on the page said.
  When the text differs from what the AI last read, *Send my changes* now
  appears under the editor, in both conditions; the turn log marks such a
  turn (`action_context.action` = `revise`).
- **What was read from the text is shown** (Elenchus condition): a line
  under each reply, *From your text: 2 claims added, 1 withdrawn*, counted
  from what was recorded, and still there after a reload.
- **Finish says when the AI has not read the latest text**, and how to talk
  about it first. Finishing anyway is allowed; the choice is recorded
  (editor event `unread_text_warning`).
- The tutorial asks the participant to change a sentence and send it.
- `integrity.json` → `capture.text`: how many turns carried a changed text,
  how many of them were the change sent alone, and whether the AI had read
  the text as submitted.

### Changed

- **The text looks as editable as it is.** It could always be edited
  throughout, but the editor was the grey of the page behind it and the one
  line saying so went away when the conversation began. The editor is now
  white like the message box, one line about editing stays above it, and
  the task folds away once the conversation has begun (*Show task* brings
  it back).

### Fixed

- **When the AI could not be reached on *Begin dialogue*, pressing it again
  was refused** and the message box stayed locked until the page was
  reloaded. The conversation now counts as begun once the AI has answered,
  so the button can be pressed again, with the draft as it then stands; a
  second press while the first is still being answered opens nothing twice.
- In the move log (`state_events`), a tension proposed on a turn whose last
  speech act was read off the text was given the source `text`; a tension is
  always the opponent's, and is now logged so.
- After a failed call, the next turn told the model that the text was
  unchanged although it had never read the change.

## [0.31.1] — 2026-12-17

### Fixed

- **When the server cannot be reached, the page says so, within 15
  seconds.** A browser that had opened Elenchus before, and then could not
  reach it, waited a minute or more on its saved copy of the page, sat on
  "…" for as long again, and then showed the ordinary sign-in page, which
  could not work: a participant or judge with a bad connection would take
  it for a problem with their account. A participant's own page said
  *This link isn't valid* whenever it could not load, which only a wrong
  link should say. Now every page says that Elenchus could not be reached,
  asks the person to check their connection, and has a *Try again* button
  that uses the same link again; a participant's page that is already on
  screen stays there if a refresh fails. A request that gets no answer at
  all, during the work too, is reported in words instead of the browser's
  "Failed to fetch" or "Load failed". The page shown when the server does
  not answer no longer tells the reader to start the server.
  - The service worker (cache `elenchus-v4`) no longer keeps a copy of the
    page: without the server it is of no use, and it was what kept a phone
    waiting.

## [0.31.0] — 2026-12-16

### Added

- **A backup by itself after each study session.** The daily backup could
  lose a day, and a participant cannot do a session again. About four
  minutes after a participant's text is handed in the server now makes a
  backup, encrypted and copied off the machine as the daily one is, and at
  least ten minutes later another if the questionnaires have been added
  since. Sessions that end close together share one; a failure is tried
  again and raises an alert. Nobody has to press anything, and only a
  session still under way can be lost with the server. The System tab says
  when a session is waiting for its backup, and in red when one that ended
  is in no backup after 45 minutes. `ELENCHUS_BACKUP_AT=off` turns these
  off with the daily one.
  - Platform migration `0041`: a new table, `backup_requests`, and a wider
    check on `backup_runs.run_kind`.
  - Measured on 152 dialectics (100 MB of data): 8 to 10 seconds a backup;
    the slowest page during one took a quarter of a second.

- **No request log holds the code of a link any more.** A participant's own
  link works for the whole study, and its code was part of the address, so
  the web server in front, and wherever its log is copied to, wrote it down
  in full (0.30.1 masked the application's own log only). In every link the
  platform makes the code now stands behind a `#`, which a browser does not
  send, and the page passes it on in a request header (`link_codes.py`).
  Nothing changes for participants or staff, and links already sent still
  work.

### Fixed

- **The login link in an email works.** It has led to a page that does not
  exist ("404") since the feature was written in May 2026; the test only
  read the text of the mail. It now opens the page and signs the person in,
  once, and a mail scanner that follows the link no longer uses it up. A
  link that has expired says so on the sign-in page.

### Documentation

- **After a restore**, the runbook now says what must be done again:
  anything since the backup, and first of all an erasure or a withdrawal.

- **A general guide for installing on a server without root**
  (`deploy/rootless-vm.md`): a machine that somebody else runs, behind
  their web server. It covers what to ask the people who run it, how to
  hand a file to the service account, setting the backup key straight
  after the install (the first scheduled backup runs at once), and a
  restore test that never touches the live settings. Its monthly log
  script writes what it did to a file the account can read, and makes up
  for a copy the storage missed.

## [0.30.1] — 2026-12-14

### Fixed

- **Links that carry a credential are no longer written in full to the
  application's log.** The web server's request log wrote every address
  as requested:
  - a participant's page link (`/?p=…`), which never changes;
  - consent, session, invitation, password-reset and sign-in links.

  The log is kept for the length of the study, so it held a working key
  to every participant's page. A new module, `log_redaction.py`, masks
  each credential as `<token>` and keeps the rest of the line. A test
  fails on any route with a `{token}` in its path, or any query parameter
  the page reads, that the module does not cover. Checked against a
  running server: without the filter the token is written, with it it is
  not. The web server in front keeps its own log of the same addresses;
  that log is configured by whoever runs it.

### Documentation

- **The installation guide for a server without root, rewritten** after a
  trial on Alma Linux 10. The application runs as a user service with
  lingering; its settings, data and log live in the service account's
  home. The trial also ran a slow model reply behind a web server that
  waits 60 seconds: the person sees the server's error page, and the turn
  is applied afterwards. Under call limits of 30 and 50 seconds the
  application answers first. The log is kept monthly, with an encrypted
  copy on separate storage. (The guide is now `deploy/rootless-vm.md`.)

## [0.30.0] — 2026-12-13

### Changed

- **The opponent now records a tension the respondent accepts or
  contests in words** (prompt `elenchus/2026-12-13`, sha256
  `95537e07…016c`). The rule that the opponent must not re-issue an act
  already applied by a button was being read as covering acts typed in
  the conversation too: an acceptance worked into a longer answer was
  often not recorded, and the reply told the respondent it had been
  ("T1 stands as a material implication"), or deferred to the button —
  so the tension stayed open, and focal, while the respondent had been
  told it was settled. The revised section says that words change
  nothing by themselves: an acceptance or contest of a tension still in
  *Open tensions*, or a retraction of a proposition still held, made in
  words, is the opponent's to record however it is put; and the reply
  must never call a tension accepted, contested, resolved or an
  implication unless the state shows it or the answer records it. The
  button rule is unchanged. Replaying the recorded turns exactly as
  sent, with the answer format (claude-opus-4-8): the acceptances that
  had been lost were recorded 15 of 15 (before: 3 of 15); those that had
  been kept, 19 of 20 as before; a contest, 3 of 3; no button action
  re-issued and nothing recorded where the respondent deferred, in nine
  control runs; no reply claimed an acceptance it had not recorded.
  **A tension "retired"** after its premise was refined away is now
  recorded as an acceptance. About 330 more input tokens a turn.
  `docs/prompts.md` → "Why acts in words" has the table. Model input in
  a study, like any prompt edit.

### Fixed

- **The note telling the opponent that a button has already applied an
  act is added only when a button sent the message.** It was added to
  any message beginning "I accept tension", "I contest tension" or "I
  retract" — the buttons' own wording, which the conversation shows
  after every press — so a respondent who typed that wording was told
  the act had been applied when nothing had, and the opponent did not
  record it. The accept and contest buttons already sent a `context`
  naming the act; the retract button now does too
  (`{action: 'retract', proposition}`), and the note
  (`Opponent._ui_action_note`) requires it. Its wording is unchanged.
  The simulator's accept follow-up is now the page's, context included.
  `tests/test_ui_action_note.py`. Model input in a study (the PI's
  decision of 2026-12-13).

## [0.29.0] — 2026-12-13

### Fixed

- **The opponent's answer is now held to its format by the provider, so
  an answer in prose only can no longer be produced.** The fix below
  removed the cause found in the rehearsal, but it still relied on the
  model choosing to follow a format instruction, and a model update, a
  prompt revision or an unusual conversation could bring the failure
  back — silently, for the participant and the staff alike. So every
  Elenchus-condition opponent call now carries the JSON schema of its
  answer (speech acts, tensions, the prose: `answer_format.py`, label
  `opponent/2026-12-13`), and Anthropic's structured outputs
  (`output_config.format`) constrain the model's output to it as it is
  generated. The prompt is unchanged. Not the baseline (prose by design),
  the report summary or the model check; not an OpenAI-compatible
  provider (support varies; those turns are recorded as unconstrained);
  not with the Phase B acts on. Each turn records the label it was held
  to and why the provider says the reply ended (`turn_log.output_schema`,
  `stop_reason`, base migration `0009`); a reply ended by the token limit
  or a refusal is logged at WARNING, and anything that still came back
  without its structure is counted by the prose-only counter below. The
  export manifest and the System tab carry the schema's label and hash,
  which `tests/test_answer_format.py` pins: **a change to the schema is
  model input in a study**, like a prompt edit. Checked against the real
  model (claude-opus-4-8), like for like with the runs before it: 55
  turns in nine sessions (the simulator's four, with the accept and
  contest buttons; two of twelve turns, two of six, one of three), **every one held to the format, every one ended normally
  (`end_turn`), none prose only, none needing recovery**. The opponent's
  behaviour is unchanged within the variation between runs — tensions
  per turn 0.56 and 0.47 against 0.53 and 0.44 with the first fix alone,
  replies as long, the same median time per turn (8.9 s and 11.5 s); the
  schema adds about 450 input tokens a turn, a fifth of a cent.
- **The Elenchus-condition opponent no longer drops its structured answer
  at the third and fourth turns.** It was sent its own earlier replies as
  the prose the respondent had read, and it followed that example: it
  answered in prose too, with no speech acts and no tensions, so those
  turns recorded nothing and showed the respondent no tension. In a
  rehearsal with the study's model (claude-opus-4-8) 18 of the first 46
  opponent turns came back as prose only, and the third turn did in all
  nine sessions that reached it — just when the first tensions tend to come;
  on the AWS machine's own records, 8 of 35. It has been so since 0.3.0,
  when the conversation began storing the prose rather than the answer.
  The opponent is now sent its earlier replies **as it wrote them** (each
  turn's `turn_log.raw_text`); what the respondent reads, and what the
  conversation stores, is unchanged. One such third turn, replayed five
  times each way: structured once as it had been sent, five times out of
  five with the replies as written. Then 51 turns in eight new sessions
  with the fix (the simulator's, with the accept and contest buttons, and
  sessions of six and twelve turns): **none prose only**, none even
  needing recovery. Per structured turn the opponent proposes tensions
  at the same rate as before (0.53 and 0.44 against 0.53 and 0.46); per
  turn overall, more (0.53 and 0.44 against 0.28 and 0.33), because no
  turn is lost. The input grows with each reply sent as written — about
  a quarter more by the sixth turn, and the first six turns cost
  $0.35–0.37 against $0.32 before. **This changes what the model is sent
  in a study session** (the PI's decision, 2026-12-13); the prompts are
  unchanged, and `docs/prompts.md` says what is sent and why. The baseline is
  unaffected: its replies are prose and were always sent as written.
- **The simulation with a real model (`elenchus sim --driver llm`) runs
  as a server does.** Every request ran on an event loop of its own,
  while the opponent builds its provider client once: each call after
  the first failed once with "Connection error" and left a connection
  open at the provider, and with two runs at once the key's limit on
  concurrent connections refused turns. One event loop now serves the
  whole run (`sim.client.one_event_loop`). And a model judge's
  justification is asked for and sent per dimension, within the route's
  600 characters — 11 of 16 ratings had been refused. Production was not
  affected, nor the scripted simulation in CI.

### Added

- **A turn the opponent answered in prose only is now counted where the
  staff see it.** Such a reply reads normally but records no claims and
  no tensions and shows the respondent no tension to accept or contest,
  so on that turn the Elenchus condition's treatment is not delivered.
  It was the norm at the third and fourth turns until the opponent was
  sent its replies as it wrote them; this is how anyone will notice if
  it comes back. Each such turn is noted on the platform as it happens
  (platform migration `0040`, `reply_structure.py`) and logged at
  WARNING; the roster shows it on the session's row, and the to-do list
  names the session and the turns ("tell the study lead"). The
  integrity report — and so each session's `integrity.json` in the
  export — carries `capture.opponent_replies`: structured, recovered and
  prose-only counts with turn numbers.
- **`turn_log.history_as_written`** (base migration `0008`): how many of
  the opponent's earlier replies a turn sent as written. NULL on turns
  recorded before this release and on the baseline.
- **`turn_log.messages_sent(con, turn_id)`** rebuilds what any answered
  turn sent the model — the conversation before it, the earlier turns'
  rows, its own — and refuses a rebuild that does not match the row's
  counts. The tests hold it to the messages actually sent.

### Documentation

- **A draft installation guide for a server without root**, the Alma
  Linux counterpart of the operations runbook, written from the trial
  installation of 12 December. (Now `deploy/rootless-vm.md`.)

### Changed

- **`capture.recovered_parses` in the integrity report no longer counts
  prose-only turns.** It counted every reply not read directly, so a
  reply that lost its structure was reported as "recovered". The count
  is computed from the turn log when the report is made, so an export
  made from now on reads every session, earlier ones included, the new
  way.

### Operations

- **Migrations**: platform `0040` (one new table) runs at startup; base
  `0008` and `0009` add columns to a dialectic's turn log when its file
  is next opened. All are additions; nothing existing is changed.

## [0.28.0] — 2026-12-12

### Changed

- **The model is sent the whole conversation, in both conditions, and
  there is no summary any more.** Until now the Elenchus-condition
  opponent was sent the last six exchanges and, after the tenth turn, a
  "rolling summary" ahead of them; the baseline assistant was sent the
  last eight exchanges and no summary. The summary did not do what its
  name says: it was always made from turns 6 to 10, however long the
  conversation had grown; it read the first 200 characters of each
  message; each one replaced the last; it reached the model as a user
  message followed by a line the model had not written (*"Understood. I
  have the dialectical context."*); and only its latest text was kept, so
  what the model was shown at a given turn could not be recovered. Worked
  out with the application's own code: at turn 21 nine earlier turns were
  in neither the summary nor the six exchanges, at turn 31 nineteen. The
  formal position and the draft were always sent whole, so what was lost
  was the conversation itself — an explanation given at turn 3, a
  question already asked. A session's conversation is a small part of
  what the model can read, so it is now sent whole, alike in both
  conditions, at a cost of roughly 10 to 50 cents more input per session
  (15 to 25 turns, an estimate). **This changes what the model sees in a
  study session**, from the eighth turn on (the tenth for the baseline);
  the prompts themselves are unchanged, and `docs/prompts.md` now says what else the model is sent
  and what it was sent before.
- **A recorded turn can be rebuilt exactly**: what the model was sent is
  the stored conversation up to that turn and the turn's own row.
  `history_window` in the turn log is the number of earlier messages
  sent; `summary_included` is always false from here on (the column
  stays, and says what a turn recorded earlier had).
- **A ceiling of 100 exchanges** on what is sent, for an ordinary
  dialectic that goes on for weeks: past it the oldest messages are left
  out and the journal says so. A study session cannot reach it — an
  exchange every 36 seconds for the hour.

### Removed

- **The rolling summary**, with everything 0.27.0 built to make it
  harmless: the call every tenth turn, its 20-second limit, the work left
  for after the reply. A summary stored in a dialectic by an earlier
  release stays in its file and is not sent; the `rolling_summary`
  purpose stays in the cost report for the calls already recorded. The
  PDF report's summary is another thing and is unchanged.

## [0.27.0] — 2026-12-12

### Added

- **A model call has an end.** One request to the provider is given up
  after 60 seconds, and a whole call — every request and every wait
  between them — after 90; the person then sees the application's own
  message and can send again. Until now the only limit was the provider
  libraries' own, ten minutes for each request: a provider that accepted
  a request and never answered could hold a participant for forty minutes
  (four requests of ten; nine of them before 0.26.1). Measured now, with
  both libraries against a stand-in that never answers: two requests,
  90.0 seconds. The
  numbers come from use — of the first 102 calls on the study's machine
  the longest took 21 seconds (median 8.7; none over 30), and the longest
  reply the application asks for, at the slowest speed seen, would take
  55 — and from the reverse proxy, which waits 120 seconds while the
  request runs on: the application now always answers first. A request
  that hangs once is cut at 60 seconds and tried again with what is left,
  which a normal turn fits in.
- **`ELENCHUS_LLM_REQUEST_SECONDS` and `ELENCHUS_LLM_CALL_SECONDS`** set
  the two limits, for a machine whose reverse proxy waits less than 120
  seconds (nginx's own default is 60). The System tab's *AI model* row
  shows the limits in force; a value that is not a number of seconds is
  not used and is reported at startup, as an alert and on that row.

### Fixed

- **Every tenth turn of a dialectic held up the whole server.** The
  rolling summary — asked of the model every twenty stored messages, in
  the Elenchus condition — was made inside the turn's request, in a way
  that let the server answer nobody until the provider had: measured, a
  4-second summary made the tenth turn take 4 seconds and an unrelated
  health check 3.95. On the study's machine the two real summaries took 5
  seconds each; a provider that hung there would have frozen every
  participant's page. The turn is now answered first and the summary made
  afterwards, without holding up anything (the tenth turn: 0.01 seconds;
  health checks meanwhile: 0.03 at most), with a limit of 20 seconds on
  its call. It is stored only if the dialectic still takes changes — a
  study text submitted in the meantime is left exactly as it was
  submitted. What the model is asked for the summary is unchanged, and
  pinned by a test. A turn sent within the few seconds the summary takes
  is built on the previous summary; before, it could not be sent until
  the summary was in.

## [0.26.1] — 2026-12-12

### Changed

- **The OpenAI library is held to one major as well** (`openai>=3.0.0,<4`;
  the requirement was `>=1.0.0` with no upper limit, as the Anthropic
  library's and DuckDB's were). 3.x is the current major — out since
  August 2026, when 2.x stopped being released — and what a fresh install
  and the automated checks had been taking unasked. A new major is moved
  to on purpose. The library is used only with an OpenAI-compatible
  provider, but it is loaded at every start whichever provider is
  configured.
- **What upgrading does to an instance.** Installing this release with
  `pip` moves the OpenAI library to 3.x (and `jiter` to 0.16 or later
  with it). Nothing the application does changed between 1.x, 2.x and
  3.x: driven against a stand-in provider on the same machine, the
  requests sent and the way replies and each kind of refusal are read
  were identical on 1.99.6, 2.43.0 and 3.68.0. The one breaking change of
  3.0 is the library's HTTP layer (`httpx2`, which the Anthropic library
  already uses); the application passes no HTTP client of its own. The
  startup check for a `brotli` package too old to read replies covers the
  OpenAI library too: on 3.68.0 beside brotli 1.1.0 a compressed reply
  could not be read, and the check said so.

### Fixed

- **One failing model call was nine requests, and could keep a person
  waiting for as long as the provider said.** The application tries a
  failed call again, and each provider library, left to its defaults,
  tried twice more *inside* each of those attempts: three attempts were
  recorded and nine requests were made. Worse, the libraries wait as long
  as the provider's `Retry-After` header asks before their own retries —
  the Anthropic library with no limit at all, the OpenAI library up to
  two minutes. Measured against a stand-in provider: a reply asking for
  3 seconds kept the caller 21 seconds; one asking for 20 seconds, 123
  seconds — past the 120 the reverse proxy waits, after which the person
  sees an error while the request runs on. Now **one layer retries**: the
  provider clients are built to make no retries of their own, and
  `LLMClient` makes at most four requests, waiting 1, 2 and 4 seconds
  between them or what the provider asked when that is longer, and
  **never more than 30 seconds in all**. A wait that would not fit is not
  begun: the call ends, and the person is told how long the provider
  asked for (*"The AI service is busy. Please send your message again in
  about 45 seconds."*) instead of watching a spinner. The same cases now:
  asked for 3 seconds, 10 seconds and four requests; asked for 20, 20
  seconds and two requests; asked for 300, an answer at once.
- **`attempts` is now the number of requests made** — in the turn log,
  the usage table, the Costs tab's *retry attempts* and the alert. It was
  the application's own count, a third of the truth when calls failed. A
  call's result also records how long it waited between requests and what
  the provider last asked for; the journal line for every call carries
  both.

### Known, and not changed here

- **One request to the provider has no limit shorter than ten minutes**
  (the libraries' own; the application passes none). A provider that
  accepts a request and does not answer holds the caller that long, once
  per attempt — four times now, nine before. And a request the reverse
  proxy has given up on still runs to its end: if the reply then arrives,
  the turn is recorded although the person saw an error (measured). A
  limit on a whole call is a decision about how long a real turn may
  take; `docs/OPERATIONS.md` §5 says what the proxy's setting decides
  meanwhile.

### Added

- **A round trip over HTTP in the test suite**
  (`tests/test_sdk_compat.py::TestARoundTripOverHttp`): the application's
  own client and each installed provider library, sent to a stand-in
  provider on 127.0.0.1 — a reply read back plain, gzip-compressed and,
  where a `brotli` package is installed, brotli-compressed; what reaches
  each kind of provider; a refused key and an over-long request named for
  what they are. Every other test stands in for the library itself, which
  is how a library move once passed the suite and failed every real call.
  It is the nearest thing to a real call the suite has; it is not one.

## [0.26.0] — 2026-12-12

### Changed

- **DuckDB 2, and held to one major** (`duckdb>=2.0.0,<3`; the
  requirement had no upper limit, and every instance with real data ran
  1.x). DuckDB 2.0 is the long-term-support line (until at least October
  2027); 1.5 loses support on 1 March 2027 and 1.4 already has. A new
  major is moved to on purpose, never picked up by a fresh install —
  which is what had been happening since 2.0 came out on 21 October: a
  fresh install, and the automated checks, ran on 2.x, and the
  application was not ready for it (see *Fixed*).
- **What upgrading does to an instance.** Installing this release
  installs DuckDB 2. Existing files keep their format and open as before;
  a dialectic created from then on is stored in DuckDB 2's format, which
  **an earlier release cannot open**. So **take a backup before
  upgrading** (*Back up now*), as for any upgrade: going back afterwards
  is `elenchus restore` of a backup under the earlier release — a backup
  is a dump, not a copy of the files, and loads under either. Both
  directions were run (a backup made under 1.5.6 restored under 2.0.1,
  and one made under 2.0.1 — with a dialectic created there — restored by
  0.25.0 on 1.5.6), and so was the upgrade in place. An open dialectic
  takes about 40% more memory under DuckDB 2 (6 MB against 4.3 MB
  measured), inside the 10 MB the limits are sized for. The Operations
  Runbook has the operator's side under "DuckDB".

### Fixed

- **Two requests reaching one dialectic in the same instant.** A
  dialectic has one database connection and the server answers on a pool
  of threads; nothing made the second request wait. On DuckDB 1.x the two
  could read each other's rows — a server error, or a page handed an
  empty or partial state with no error at all; on DuckDB 2 the second
  request is refused outright. The test suite sends one request at a
  time and showed neither. Measured over HTTP against a running server
  (six people with two tabs each, a change every 0.3 s, three tight
  loops on one dialectic, a backup every 1.5 s, for 25 s): 0.25.0 on
  DuckDB 1.5.6 — 171 server errors and 248 wrong answers in 16,931
  requests; 0.25.0 on DuckDB 2.0.1 — 2,467 server errors in 21,812, and
  a backup that missed a dialectic; this release on DuckDB 2.0.1 — none
  in 18,803, every backup complete. At an ordinary pace 1.x showed no
  failures; DuckDB 2 failed one request in three. Every connection now
  takes one call at a time (`serialized_connection.py`), as the platform
  database's has since the same fault showed there as random sign-outs.
- **A dialectic opened by several requests at once** — a page load right
  after a restart. Each thread opened the file for itself, and opening
  rebuilds the id counters, so the openings collided ("Sequence …
  already exists", a server error for the requests that lost). One
  thread now opens it and the others wait.

### Added

- **The DuckDB version in the startup log and on the System tab**
  (`DuckDB 2.0.1` in the journal; beside the release in the *Release*
  row; `duckdb` in `GET /api/admin/system`), **and a startup check**: a
  DuckDB of another major than the release is made for is an ERROR, the
  critical alert `duckdb.major_not_supported` and a red line in that row.
  The requirement stops an installer from choosing another major, not a
  person. An export's manifest and a backup's already carried the version.

## [0.25.0] — 2026-12-12

### Changed

- **No sampling temperature is sent to Anthropic any more.** Anthropic's
  API version `2026-10-21` refuses a request that carries `temperature`,
  `top_p` or `top_k` on every model, even at the default value, and its
  library has no such argument from 1.0 on. The application sent
  `temperature = 1.0` — the provider's default — on every call; it now
  sends none, so the output is sampled exactly as before. What is recorded
  is what was sent: `turn_log.temperature` and a probe run's temperature
  are NULL for these calls. `ELENCHUS_TEMPERATURE` now applies to an
  OpenAI-compatible provider only (sent only when set); on the Anthropic
  protocol a value other than 1.0 is never used and is reported at startup
  and after a settings change as an ERROR and the alert
  `temperature.not_settable`.
- **The Anthropic library moves to 2.x** (`anthropic>=2.0.0,<3`; it was
  held below 1.0 in 0.24.0). Requests now carry API version `2026-10-21`.
  Two things an operator may notice: the API key is sent as
  `Authorization: Bearer` instead of `X-Api-Key` — the Claude API takes
  either, but **a proxy or gateway behind a custom Anthropic-protocol
  endpoint (`ELENCHUS_BASE_URL`) that reads only `X-Api-Key` must be
  changed to read `Authorization`** — and the library's HTTP layer is
  `httpx2`, the maintained fork of `httpx` by its original author
  (published by Pydantic), which arrives as its dependency. The library
  is licensed under Apache 2.0 from 2.0.0 (earlier versions: MIT). The
  requirement stays within one major on purpose: a new major is moved to
  deliberately, not picked up by a fresh install.

### Added

- **A startup check for replies that cannot be read.** The 2.x library's
  HTTP layer uses the `brotli` package whenever one is installed and
  needs 1.2.0 or later; beside an older one every successful reply fails
  as a "connection error", while a refused key still comes through. The
  project requires no `brotli` and a fresh install has none, so only an
  environment with a stray old copy is affected. The server now says so
  at startup with an ERROR and the critical alert
  `provider_library.brotli_too_old`. Found by the first real call on the
  new library.
- **Which provider library a process runs on** is in the startup log, on
  the System tab beside the AI model (with the sampling temperature in
  force) and in each study export's manifest
  (`versions.provider_libraries`).

## [0.24.0] — 2026-12-12

### Added

- **`ELENCHUS_HOST` / `--host`: where the server listens.** Behind a
  reverse proxy on the same machine, `ELENCHUS_HOST=127.0.0.1` makes the
  proxy the only way in; until now the plain-HTTP port answered on every
  network interface and a firewall had to cover it. The default is
  unchanged (`0.0.0.0`).
- **`ELENCHUS_PUBLIC_URL`: the address in mailed links** (`public_url.py`).
  Invitations, login links and password resets begin with it when it is
  set. Without it they begin with the address the request arrived at, as
  before — right only when the proxy passes on the visitor's `Host` and
  `X-Forwarded-Proto`. A value that cannot be the start of a link is
  never used: the server logs an ERROR at startup and raises the alert
  `public_url.invalid`.
- **The System tab's *Address* row** shows what a mailed link would begin
  with, in red when that is not the address the admin is reading the
  page at, and where the application listens (`GET /api/admin/system` →
  `network`).

### Fixed

- **A fresh install could not get a reply from the model.** The Anthropic
  library was allowed at any version from 0.40 up, and from 1.0 on its
  `messages.create` takes no `temperature` — which the application sends
  on every call — so an installation made today, taking the newest
  library, failed every call with *unexpected keyword argument
  'temperature'*. An existing installation that was never upgraded was
  not affected. The library is now kept below 1.0, and a test
  (`tests/test_sdk_compat.py`) holds the installed provider libraries to
  what the application sends; no other test could see it, because every
  other test puts a stand-in in the library's place.
- **`elenchus sim` on an instance set up for production.** With
  `SESSION_COOKIE_SECURE=true` the simulation's clients, which spoke plain
  http, were signed out again by their next request, and the run failed
  with a wall of 401s. They now speak https.
- **The Operations Runbook's installation could not start.** It put the
  program under `/home` and then ran it from a unit with
  `ProtectHome=true`, which hides `/home` from the service; it now uses
  `/opt/elenchus`, as the proof-of-concept recipe always did. The unit
  also says that a directory backups are copied to must be named in
  `ReadWritePaths`, or every copy fails.

## [0.23.0] — 2026-12-11

### Changed

- **The coverage checklist is a pass of its own, after the ratings**
  (platform migration `0039`). A judge who has read the checklist would
  not rate coverage independently of it, so it is no longer on the rating
  form. Judges rate and rank their whole queue first; a researcher then
  **opens the checklist pass** — once, when no more pairs will be
  assigned — and each judge whose queue is complete answers the checklist
  for each of their texts. From that moment that judge's ratings and
  rankings are locked and nothing more is assigned in the study. The
  guess stays last. The To do list says when to open the pass and who has
  texts left.

## [0.22.0] — 2026-12-11

### Added

- **The release each session ran under** is recorded with the session
  (`session_releases`, platform migration `0038`): when it opens and
  whenever its state changes. In the export: `session.json` → `releases`.
- **The study's protocol log** (`study_log.py`; the Study tab's *Protocol
  log*). One list of every session's deviations, every withdrawal, and
  entries made there for what neither can hold: a deviation not tied to
  one session, or a request to see or correct someone's data. Entries are
  never edited or removed. In the export: `protocol_log.json`.
- **The move log of the structured session is part of the participant's
  review and of the open release** (`moves.json`): every claim, denial,
  retraction and tension in the order it happened. Striking a claim out
  of the record strikes it out of the move log too.

### Changed

- The open release says what it is: what participants allowed, **before
  de-identification** — `manifest.json` carries `deposit_ready: false`
  and what remains to be done. Release format `3`; study export format
  `11`; `docs/data-access.md` policy version 12.

## [0.21.1] — 2026-12-11

### Changed

- **The open release's `participants.json` carries each participant's
  screening answers and the date of each of their sessions** (the day,
  not the time of day), under their code — covariates the analyses use.
  A participant whose data was erased keeps only the code, the sequence
  and the fact. Release format `2`; `docs/data-access.md` policy
  version 11.

## [0.21.0] — 2026-12-11

### Added

- **The participant's review of their own material** (`material_review.py`,
  platform migration `0037`). "Before anything of yours is released, we
  send you your own material. You then have 14 days to ask us to remove
  passages or to withhold any item entirely." The review **opens by
  itself when a participant's last session ends** — for someone who
  agreed to open publication and has not withdrawn — and is done on their
  own page: each text, each session's exchanges with the model and the
  record of claims and tensions, in passages; any item can be withheld
  and any passage struck out by clicking it, as often as they like until
  the 14 days are over. The roster shows where each review stands and how
  much is affected, never which or what. Nothing for the administrator to
  send or collect.
- **The open release** (`open_release.py`; admin only). One archive of
  what may be published: for every participant the panel's ratings and
  their questionnaire answers under a code; and, only for those who
  agreed and whose review is over, their texts, transcripts and records —
  less what they withheld, with removed passages marked. A release built
  while reviews are running is marked partial and says whose. In the
  audit log; removed from the server by an erasure, like the exports.
- **The judges' coverage checklist** (`coverage_checklist.py`, platform
  migration `0036`). A study's checklist — points per topic, drawn from
  published documentation, in a JSON file the study team uploads on the
  Judging tab — is completed by each judge **with each text's ratings**:
  under the four dimensions, the points of that text's topic, each with
  an answer (by default *not covered* / *covered*; the file can name two
  to five options). A text is not rated without it. Every submission is
  kept, stamped with the checklist's version and SHA-256. *Panel
  progress* counts it, and a checklist uploaded or replaced after judges
  have started puts each of them on the To do list. In the export's
  `text_judging.json`: `coverage_checklists` and, per assignment,
  `checklists`.

- **Withdrawal** (`withdrawal.py`, platform migration `0035`). The
  roster's **withdraw…** records that a participant has stopped with
  their data **kept** — a session under way is closed, their links stop
  offering sessions, nothing more is scheduled or chased — or, for an
  administrator with the code typed out, **erases** it: the per-session
  databases, the content of their texts, questionnaire answers, session
  records, the interview text, and their name and screening answers. The
  code and allocated cell, the consent record, session tombstones, cost
  rows, the log and **the panel's ratings of their texts** stay (each
  text keeps its row without its content; no judge is shown it again). Judges are withdrawn
  from *Panel progress* the same two ways. Every withdrawal is logged
  (the *Withdrawals* box; `withdrawals.json` and `participants.json` →
  `withdrawn` in the export); an erasure is logged before it starts, and
  one that did not finish says so and completes when run again. The box
  names earlier export downloads and checks the backup retention against
  the 30 days promised.

- **One link per participant** (`participant_page.py`, platform migration
  `0033`). Each participant has a page of their own behind one personal
  link — *Copy their link* on their row — which is the only thing the
  administrator sends, once. The page has the consent form (and
  afterwards the participant's copy), and each of their two sessions with
  a **Start** or **Continue** button when it is open and otherwise the
  reason it is not: not scheduled yet, the consent form first, session 1
  first, or the time from which it opens. It shows a session's number and
  nothing else about it, and nothing about the participant that they did
  not type there. A finished session's last screen leads back to it.
  Session links and consent links already sent go on working; someone
  enrolled before this release has *Make their link*.
- Consent asked again, or a form uploaded after someone was enrolled,
  appears on the same page: there is nothing new to send.
- **The judges' consent form** (`judge_consent.py`, platform migration
  `0034`). A study can have a consent form for its expert judges beside
  the participants' — the same file format with `"audience": "judge"`,
  uploaded with the same button. Each judge completes it **in their own
  queue, signed in, before their first pair**: nothing is sent and
  nothing is collected, and until it is in that study's pairs cannot be
  listed, opened, rated, ranked or guessed at. *Panel progress* shows
  each judge's consent, the completed form and *ask again*; the To do
  list names a judge whose form is not in. The export's
  `text_judging.json` gains `judges` (that consent was given, under which
  version, when).

- The study export is format `10`: `participants.json` → `withdrawn`,
  `withdrawals.json`, and in `text_judging.json` `judges`,
  `coverage_checklists` and `assignments[].checklists`.
- `docs/data-access.md` policy version 10 covers all of the above.

### Changed

- **Less for the session administrator to do.** A block's probe run and
  the check of the designated model are now made by the platform itself
  when a participant is scheduled for session 1 (or enrolled, in a study
  without a seed); the manual buttons remain for when that could not be
  done.
- **Run the baseline** makes all the planned baseline runs from one press.
- Scheduling session 1 offers to make the **researcher's statement** on the
  participant's consent form in the same step.
- The roster has a **To do** list above the participants: what is waiting,
  and whether it is waiting on you, on the platform or on a participant.

## [0.20.0] — 2026-12-11

### Added

- **Consent on the platform** (`consent.py`, platform migration `0032`).
  A study's consent form — its approved wording, uploaded as a JSON file
  in the Study tab's new **Consent form** card — is completed by each
  participant through a **personal consent link**: a page that needs no
  account, with a tick per statement and the typed name that stands for a
  signature. What was agreed is stored with the form's version and the
  time, and the same link keeps showing it as the participant's copy.
- **No consent, no session.** In a study with a consent form, a
  participant's first session is not scheduled, and a session link does
  not open for the first time, until their form is in. The participant is
  told what to do; a session already under way is never interrupted.
- On the roster, a *consent* line under each participant: whether the form
  is in, under which version, and what they chose about open publication,
  interview quotations and future contact. **Read the form** shows it
  statement by statement and lets the signed-in member of staff make the
  **researcher's statement**; **Ask again** (with a reason) sets a consent
  aside until the form is completed again, keeping the earlier one on
  record. The session log shows the written consent beside the spoken one.
- The study export (format **7**) carries, under each participant's code,
  whether consent was given, when and under which version, and the two
  choices that govern release; and `consent_forms.json`, the wording. The
  consent records themselves are in no export.
- `docs/consent-form-example.json` — a practice form — and a seventeenth
  step in the runbook's practice run.

### Changed

- `docs/data-access.md` is at **policy version 9**: it describes the
  consent form, what is held and who reads it.

## [0.19.0] — 2026-12-10

### Added

- **A study's designated model** (`designated_model.py`, platform migration
  `0031`). In the Study tab's new **Model and probe set** card a study is
  given the one model identifier it runs on, and a line says whether it
  is **active**: designated, the application set to exactly that
  identifier, and the provider — asked since — reporting exactly that
  identifier. **Check now** asks with one minimal call. A name the
  provider answers under another identifier is called what it is, a
  floating alias. Changing the designation needs a reason, and every
  designation is kept.
- **A session answered by another model is caught when it happens**: the
  call logs a `model_mismatch` deviation on the session, the session's row
  says **MODEL DIFFERS** in red, and a HIGH alert goes out. A session
  opened while the application is set to another model raises an alert
  before anything is sent. Nothing is stopped by either.
- **The drift-monitoring probe set** (`drift_probe.py`). The study team
  uploads a JSON file of commitment sets, each marked as expected to draw
  a tension or not; a **run** puts every set to the Elenchus opponent as a
  session would, one at a time, and keeps what came back. Runs are
  *baseline* runs, the run *before block N*, or *extra* ones. Each run
  gets a tension-proposal rate and a spurious-contradiction rate; once the
  baseline has its planned runs, a later run is **flagged** when either
  rate is more than two baseline standard deviations away (both figures
  are the probe set's own). The roster shows each participant's block and
  whether it has had its run.
- `docs/probe-set-example.json` — four commitment sets to practise with —
  and a sixteenth step in the runbook's practice run.
- The study export (format **6**) has `model.json` and `probes.json`; the
  Costs tab has *Probe-set runs* and *Model checks*.

### Changed

- The session log's model line names the study's designated model and
  turns red when the session's calls were answered by anything else.

## [0.18.0] — 2026-12-10

### Added

- **The task clock can be paused, and time lost can be given back** — the
  session protocol's two rules (`session_clock.py`, platform migration
  `0030`). On a session's row in the Study tab, while it is on its main
  task: **Pause clock** stops the participant's clock — their screen says
  *Session paused* within a few seconds, the task takes no turn and
  cannot be finished, and the time is never up while the pause lasts —
  and **Resume clock** starts it again and stores the pause's length.
  **Give back time** steps the clock back by the minutes a technical
  failure or interruption cost (under half the task in all; more is
  refused, with the protocol's reason) and logs the deviation with its
  length and cause in the same act. Time on the task — on the
  participant's clock, on the administrator's, and stored with the
  submitted text — is the time since the task began, less the pauses,
  less the time given back.
- **The roster shows each participant's clock** while they are on the main
  task, ticking, and refreshes itself while a session is under way.
- **The session log** (`session_log.py`): *Session log* on a session's row
  opens the protocol's log sheet, filled in from the record — times,
  sequence, condition and topic, the model the application is set to and
  what the provider reported for the session's calls, pauses with their
  lengths, time given back, deviations, the minute the text was
  submitted, the questionnaires — with the two things only the
  administrator knows: whether consent was confirmed aloud, and anything
  the participant said about foreknowledge, distress or the procedure.
  Saving again corrects a slip; every entry is kept. The roster says
  *log ✓* or *log not filled in*.
- Protocol deviations take an optional **length in minutes**, and two more
  kinds from the protocol: *personal information typed* and *knew the
  topic in advance*.
- The study export (format **5**) has `clock.json` and `session_log.json`
  in each session's directory, `minutes` on each deviation, and the
  questionnaire version and order in the manifest. Staff who only ran
  sessions are pseudonymized like those who enrolled people.
- `GET /api/study/session/clock` — what the participant's page asks every
  few seconds during the task; it reads and ends nothing.

### Changed

- **The questionnaires are given in the session protocol's order**:
  NASA-TLX, the Epistemic Experience Questionnaire, Trust in Automated
  Systems, SUS (they ran NASA-TLX, SUS, Trust, EEQ). `INSTRUMENT_VERSION`
  is now `2`, so a stored response says which order it was collected in.
- `docs/data-access.md` is at **policy version 8**: it spells out what the
  study team logs about a session.
- The runbook says what the clock does (it has ended the task since
  0.9.0; two paragraphs still said it didn't), has a section on the
  session log, and its practice run's step 10 practises the clock and the
  log; `tests/test_practice_run.py` walks it.

## [0.17.0] — 2026-12-10

### Added

- **Interview transcripts.** An admin uploads the text of a participant's
  interview on the participant's *interview* line in the Study tab
  (`interview_transcripts.py`, platform migration `0029`). The audio never
  reaches the server: the upload records the interviewer's confirmation
  that the recording and every local copy are deleted — given at upload,
  or afterwards within 72 hours, after which the line shows it as overdue.
  One transcript per participant; text files only; a transcript can be
  downloaded (named by the participant's code) and removed with a reason
  (the text is deleted, a note stays). Admins only. Each upload, download
  and removal is in the audit log under the participant's code
  (`transcript_downloaded`, `upload_removed` are new entries there).
  Transcripts are in no export.
- The runbook's practice run has a fifteenth step for it, and
  `tests/test_practice_run.py` walks it.

### Changed

- `docs/data-access.md` is at **policy version 7**: it describes the
  interview transcript, who can read it, and that it can be removed.

## [0.16.0] — 2026-12-10

### Added

- **An audit log.** Who signed in, made or downloaded an export,
  downloaded a key from codes to names, opened a study's participant list
  or uploaded a file, and when — in the database (`audit_log.py`, platform
  migration `0028`), read from a new **Audit log** card on the System tab
  (`GET /api/admin/audit-log`, admins only; filter by kind, page back,
  download as JSON). Until now exports and names-key downloads were lines
  in the server journal, which only the person with access to the machine
  could read. An export is entered by the code that builds it, with the
  archive's SHA-256; a download before the file is sent; a look at a
  participant list once an hour per person and study. An export or a key
  that cannot be entered is not handed over; no entry is ever changed.
  New alert: `audit_log.write_failed`.

### Changed

- `docs/data-access.md` is at **policy version 6**: it says that sign-ins
  are recorded and describes the audit log.
- `auth.create_session` takes `method=` (how the person signed in) and
  `study_export.export_study` takes `exported_by=`; both default to "on
  the server itself".

## [0.15.0] — 2026-12-10

### Added

- **The server backs itself up every day.** A task inside the server
  (`backup_schedule.py`) makes a backup at `ELENCHUS_BACKUP_AT` (HH:MM UTC,
  default `09:00`; `off` = none) and catches up after a restart if the
  server was down at that time. It needs no cron job and no stored admin
  password. Whether today's backup is still owed is decided from the new
  `backup_runs` table (platform migration `0027`), which records every
  run, by schedule or by hand, finished or failed. A failed scheduled
  backup is retried hourly, three times at most, and each failure raises
  an alert.
- **Encrypted backups.** With `ELENCHUS_BACKUP_KEY` set, every archive is
  written as `….tar.gz.enc` (AES-256-GCM in authenticated chunks, key
  derived with scrypt; the format is documented in `backup_crypto.py`) and
  the plain archive is removed. A key that is set but shorter than 20
  characters makes backups fail rather than fall back to plain. The key
  must also be kept somewhere other than the server.
- **A copy off the machine.** `ELENCHUS_BACKUP_COPY_DIR` names a directory
  on other storage; after every run each encrypted archive that isn't
  there yet is copied and checked by SHA-256, so a day the storage was
  unreachable heals at the next run. An unencrypted archive is never
  copied, and the directory is never created (an unmounted share fails
  instead of filling the local disk).
- **Retention by age, in both places.** Archives older than
  `ELENCHUS_BACKUP_RETENTION_DAYS` (default 14; `0` = for ever) are deleted
  after every run; the newest is always kept.
- **`elenchus restore`.** `elenchus restore ARCHIVE --into DIR` rebuilds a
  data directory from an archive (decrypting it with `ELENCHUS_BACKUP_KEY`
  or `--key-file`), never over existing data, and reports how long each
  phase took; `--verify-only` loads everything in memory and writes
  nothing. `tests/test_restore.py` is the round trip.
- **The System tab's BACKUPS card** shows the schedule and the next run,
  whether backups are encrypted, whether and where they are copied, the
  retention period and the last runs. New alerts: `backup.failed`,
  `backup.partial`, `backup.copy_failed`, `backup.copy_refused`,
  `backup.copy_same_disk`.
- **A key that is the text of a command is caught.** An env file is not a
  shell script, so `ELENCHUS_SECRET_KEY=$(openssl rand -base64 36)` in one
  makes those characters the key. A backup key of that shape is refused
  (the backup fails, as for a key that is too short); for the master key
  the server logs an ERROR at startup and raises the alert
  `secret_key.unexpanded`, and keeps running.

### Changed

- `POST /api/admin/backup` runs the same pipeline as the schedule. Without
  `keep` it applies the age rule instead of keeping the 14 newest; it
  returns 409 while another backup is running and 500 with a message when
  the backup fails. Its response also carries `encrypted`, `copy` and
  `outcome`.
- Archive names carry UTC, and an archive holds a `manifest.json`; each
  dialectic's dump is under its file path (`bases/{owner}/{file stem}/`),
  no longer under its name.

### Fixed

- **A per-dialectic dump could not be loaded back.** DuckDB writes a
  dump's views in alphabetical order, and `base_sequents` reads
  `current_assessments`, so `IMPORT DATABASE` failed on every dialectic's
  dump — in backups, in the study export's `base/` directory and in
  records archives. Nothing had ever tried to load one. Dumps are now
  written in an order that loads (`duckdb_dump.py`), and `elenchus restore`
  repairs older archives as it reads them.
- **A dialectic's name could steer where a backup wrote.** The dump
  directory was built from the name as typed, so a dialectic named
  `../../x` or `/tmp/x` made the backup write its dump outside the backup
  directory. The layout no longer uses names.
- A backup now dumps each dialectic under that dialectic's lock and
  through its own cursor, so it cannot start inside a turn's transaction.
- **The by-hand setup recipe wrote a command as the master key.**
  `deploy/manual-poc.md` had `ELENCHUS_SECRET_KEY=$(openssl rand -base64
  36)` inside a quoted heredoc, which writes the text and never runs it.
  The recipe now generates the key with a command of its own and checks
  the file. (The running instance was checked: its key is a generated one.)

## [0.14.3] — 2026-11-07

### Changed

- **The task brief names the four rating dimensions.** Participants are
  told, on the welcome page and at the end of the brief beside the
  editor, that the text will be rated on coverage, correctness,
  concision and whether the reasoning holds together — the panel's four
  dimensions in the rubric's own words. The Registered Report (§2.5)
  says they are told this; the brief had not said it. A static test
  (`tests/test_study_ui_guards.py`) ties the sentence to
  `text_judging.DIMENSIONS`, so a dimension can't be renamed without the
  brief following. The judge guide tells the panel the writers were
  told.

## [0.14.2] — 2026-11-07

### Fixed

- **The dialogue column can no longer be squeezed out** (#48). Each side
  pane could take 40% of the window and the writing pane another 40%,
  leaving the dialogue a sliver and pushing the right divider off-screen
  where it couldn't be dragged back. The panes are now fitted so the
  dialogue keeps at least 320 px — the pane not being dragged gives way
  first — and refitted when the window or the set of visible panes
  changes, since stored widths may come from a wider browser.
- **A way out of the study screens** (#49, #50). A study link signs the
  browser in as that session's own passwordless participant, so once the
  session was over the root URL showed *No active session* (or *All done*)
  and nothing else — including to a researcher who had opened a
  participant's link in their own browser, who then took it for a caching
  fault. Those screens now carry a *sign out* link back to the sign-in
  page, and *No active session* says what happened.
- **An invite's kind must be chosen** (#51). The Invites form had quietly
  defaulted to `user`, so a judge's invite could go out as a user's. There
  is no default now, each kind says what it can do, and ISSUE stays off
  until one is picked.

### Changed

- **American spelling in the docs and the interface** (#47): *enroll*,
  *enrollment*. Code identifiers, routes and the data model are unchanged.
- **High contrast theme and a front-page text-size control** (#45). A
  third theme — white on black, no greyed text, bright borders, a yellow
  accent — beside light and dark; and the theme and text size are now on
  the sign-in page and every study screen, not only in the settings
  modal, so a participant can set them before anything else. Both are
  applied before the page renders, so a reload doesn't flash.

## [0.14.1] — 2026-10-13

### Changed

- **The Sequents pane is the Implications pane.** The right-hand pane of
  the dialectic interface, its top-bar toggle (now `IMPLICATIONS T:… I:…`),
  its empty state and the PDF report's section are named for what they
  hold — the open tension and the accepted material implications — rather
  than for the sequent form they are written in. The guide and the
  architecture page follow. Nothing in the data or the API changes.

## [0.14.0] — 2026-10-07

### Changed

- **The first draft is the positum** (both conditions;
  [design note](design-notes/text-as-positum.md)). The task — and the
  tutorial — opens on the editor with the conversation locked; once a
  first draft exists (fifty words or three sentences; twenty or two in
  the tutorial) the participant presses *Begin dialogue* and the draft is
  sent as the opening of the conversation. Every later turn carries the
  text as it stands and, for the opponent, the text as of its last turn.
  In the Elenchus condition the text is the authoritative statement of
  the position: a claim added to the draft is a commitment, one removed a
  retraction (logged with source `text`), and the opponent may raise
  tensions within the draft and between draft and conversation — but
  never writes prose for the participant. The baseline assistant sees the
  draft and helps with it as an assistant would, drafting included. The
  ordinary interface keeps its chat-box positum and is unchanged.
- **Prompts** `elenchus/2026-10-07` (THE TEXT section) and
  `baseline/2026-10-07` (sees the draft); the previous labels stay in the
  history. Base migration 7 records which draft each turn was shown
  (`turn_log.draft_snapshot_id`).

## [0.13.1] — 2026-10-03

### Fixed

- **Platform migration 26 failed on DuckDB 1.5** when `actors` had rows:
  an `ADD COLUMN … BOOLEAN DEFAULT false` followed by another `ALTER
  TABLE actors` in the same transaction is refused at commit ("another
  transaction has altered this table"). The deploy rehearsal caught it
  and the box stayed on 0.12.0; 0.13.0 was tagged but never published.
  The migration now adds the DEFAULT column last, the rule is in
  `migrations/README.md`, and a static test refuses the pattern in any
  later migration.

## [0.13.0] — 2026-10-03 *(tagged, not published)*

### Added

- **The notice.** No account opens without its holder having read what
  Elenchus records, who can see it and how to delete it; the notice is
  versioned, the version accepted is recorded with the account, a
  rewording shows it again, and accounts that predate it see it once on
  their next sign-in. **Privacy**, on the home page, shows it at any
  time. Study participants are never shown it — their consent is the
  study's. Platform migration 26.
- **The research-use choice.** *My dialectics may be used in the
  project's research*, under a pseudonym: off unless turned on, on the
  sign-up form or under Privacy, revocable there at any time; every
  change is recorded.
- **The research export** (Dialectics tab → Research use, admins): the
  records of every ordinary dialectic whose owner's choice is on at that
  moment, owners as `U-001`, …, the key in a separate admin-only file;
  each dialectic taken is a records download in the access log under
  *Owner agreed to analysis*. Study records are never included.
- **Owners see who looked.** The list marks a dialectic an administrator
  has looked at; **ACCESS** in the dialectic lists each occasion — when,
  what, who, and the kind of reason, never the sentence.

### Changed

- **[Who Can See What](docs/data-access.md) is at policy version 5**:
  the notice, the choice and the owner's view are described.

## [0.12.0] — 2026-10-03

### Added

- **An administrator can delete an ordinary dialectic** — from its
  read-only view, for a reason of its own (the owner asked for it; their
  account is being closed; an abuse or policy concern; other), with the
  dialectic's name typed back. The reason given to look at it does not
  carry over. The deletion is written to the access log beside the views
  and the entry outlives the dialectic. Study records — a real study's or
  a development study's — are never deleted through the application.
  Platform migration 25.

### Changed

- **[Who Can See What](docs/data-access.md) is at policy version 4**: an
  administrator's deletion exists and is described; the last staff path
  to study content outside the export is gone (see *Removed*).

### Removed

- **The legacy paired-report flow.** An earlier design had the LLM distil
  each study session into a structured report (`generate-report`) and
  judges compare report pairs (`judge-packages`, `judge-assignments`,
  `/api/judge/queue`, `/api/judge/assignments/*`). The pilot judges the
  participants' own texts, and generating a report sent a participant's
  dialogue to the model at a researcher's request — a staff read of study
  content outside the export and outside *Who Can See What*. The routes,
  `study_reports.py`, the Study tab's report column and GEN button, the
  Judging tab's LEGACY block, the judge's legacy queue and rating view,
  and the export's `judging.json` / per-session `reports.json` are gone
  (export format 4). The tables stay in the schema; nothing writes to
  them.

## [0.11.0] — 2026-10-02

### Added

- **The opponent's prompts are versioned files** (`src/elenchus/prompts/`),
  one per family — `elenchus`, `baseline`, `phase_b` — each with a label
  (`elenchus/2026-06-10` …), a date and a note on what the revision
  changed; the text is byte-identical to the constants it replaces, so
  every hash recorded so far still matches. Every exchange with the LLM
  now records the prompt's **version label** beside its name and hash
  (base migration 6); the export manifest, the System tab and the server
  log at startup list the label and hash of each family in force. A test
  pins each label and hash, so a prompt cannot change without its label,
  the history page and this changelog changing with it. The history and
  the revision procedure are on the new docs page *The Opponent's
  Prompts*.
- **`ELENCHUS_PROMPT_DIR`** lets a development instance run candidate
  prompts from a directory of same-named files, recorded under their own
  labels; it is refused — logged, packaged prompts used — on an instance
  that carries a study with an allocation seed, whose prompt is frozen.
- **Development studies.** A study set up with *Development study* ticked
  is one the team runs on itself to tune the system: its sessions are
  participant sessions in every respect — practice, task, clock, writing
  pane, the frozen record — but their records can be opened in the
  Dialectics tab like any other dialectic, under a reason, read-only,
  logged (the log says *development study*). A development study can't
  carry an allocation seed, a seeded study can't be marked, and the mark
  is fixed once anyone is enrolled, so a real study's records can never
  be opened by a later edit. Its export's manifest says what it is.
  Platform migration 24.
- The System tab shows the **prompt versions** in force (label, hash on
  hover) and whether a prompt directory override is active.

### Changed

- **[Who Can See What](docs/data-access.md) is at policy version 3**: the
  development study is the one kind of study record staff may open in
  the application. Everything else stands.
- Every exchange's turn-log row and the study export's manifest record
  the prompt's version label (see *Added*).

## [0.10.0] — 2026-10-02

### Added

- **The Dialectics tab** (admins): find a dialectic, view it, download its
  records. A list of every dialectic as metadata — name, owner, kind, last
  activity, turns, cost, how often looked at — searched, filtered and
  sorted over names and owners, never over what was written. **View** asks
  for a reason (a category and a sentence) and then shows the conversation
  and the position read-only; **PDF** and **Records** download the report
  and the raw records under the same reason, which covers that dialectic
  for thirty minutes. Every fetch goes into an append-only **access log**
  (who, which, whose, why, when), shown in the tab, downloadable, and in
  the System tab. Study records are listed by participant code and cannot
  be opened: their content comes from the study export. Platform
  migration 23.
- **Records** for owners: from any of your own dialectics, download
  everything held about it — position, conversation, turn log, state
  events, a database dump — as one archive. The same archive an
  administrator receives under a reason.

### Changed

- **[Who Can See What](docs/data-access.md) is at policy version 2**: an
  administrator's read-only view now exists and is described; ordinary
  dialectics are not used for research without the owner's agreement,
  recorded as the reason for the download.

## [0.9.5] — 2026-10-02

### Security

- **An administrator could read, change and delete every dialectic, and
  opening the admin home page unfroze archived study records.** Admins
  bypassed the ownership check on all seventeen dialectic routes, and the
  admin list opened a session of the admin's own on every base it showed;
  on a study task base that row stood in for the participant's study
  session, so a submitted session's base accepted edits again. Now only
  the owner reads, writes or deletes a dialectic — an admin gets the same
  *not found* as any non-owner; lists hold the caller's own dialectics and
  create nothing; the study session is found by its token; a study record
  takes changes only from its own participant and cannot be deleted
  through the API. Platform migration 22 removes the session rows held by
  non-owners, and the consistency check reports any that reappear. Until
  the read-only admin viewer ships, nobody but its owner can open a
  dialectic in the application.

### Documentation

- **[Who Can See What](docs/data-access.md)** — the policy, in force from
  this release: what is recorded, who can see it and under what
  conditions. The decision record is
  `design-notes/content-access-policy.md`; the admin guide, the runbook's
  ground rules and the probes page say the same.

## [0.9.4] — 2026-09-29

### Fixed

- **The consistency check reported every dialectic with a space in its
  name as both missing and orphaned.** A base is registered under its
  name as typed but stored under a sanitized file stem; the audit compared
  the two verbatim. It now matches through the registry's own sanitizer
  (`sanitize_base_name`), so the System tab's check is clean on the PoC
  box's June dialectics.

## [0.9.3] — 2026-09-28

### Fixed

- **The System tab called a console-backend "send" "accepted by the mail
  server".** With no mail backend the platform only writes the message to
  the server log; the delivery outcome now records which backend handled
  it and the tab says the message was written to the log and not sent.

### Changed

- `POST /api/admin/invites` refuses unknown fields (422) instead of
  dropping them: an `email` where `intended_email` was meant used to issue
  an invite with no address, so the sign-up form asked for one and the
  Invites list showed no recipient.

## [0.9.2] — 2026-09-28

### Fixed

- **Judges guessed without the text in view.** The last-step page listed
  each text by topic only; it now shows the text again, with its word
  count, above the question about how its writer worked.
- **The runbook's practice run contradicted itself.** Step 7 let the clock
  end the first session and step 8 then said to press *Finish session*.
  The steps now end session 1 by the clock and session 2 by hand, and the
  practice-run test does the same.

### Changed

- The baseline condition's transcript labels its speakers *You* and
  *Assistant* instead of *Respondent* and *Opponent* — protocol
  vocabulary in the ordinary-assistant condition.

### Documentation

- The runbook's practice run now says to sign the practice judge up under
  an email address that isn't already an account's (one address can't
  hold two accounts), with a plus-address as the example; the practice-run
  test checks that the admin's own address is refused in plain words and
  that the invite survives the refusal.

## [0.9.1] — 2026-09-27

### Fixed

- **Judges ranked a pair without the texts in view.** The ranking sat below
  both rating forms, and each text was clipped to a fixed height, so by the
  time a judge reached "which is better?" both texts had scrolled away. The
  pair page now puts each text and its form in a column that scrolls on its
  own, and the ranking with the submit button in a bar that stays at the
  bottom, so either text can be re-read while choosing.

## [0.9.0] — 2026-09-27

The platform brought into line with the study's Stage 1 Registered Report
(`design-notes/registered-report-conformance.md`), ahead of the training of
2026-10-01. Five additive platform migrations (17–21) and one base migration
(5); no data is dropped.

### Changed

- **Judging is by pairs** (Registered Report §2.5–2.6). A judge now sees a
  participant's two texts together as *Text A* and *Text B* — labels drawn
  per participant and per judge — rates each on the four dimensions with a
  **one-sentence justification per dimension** (required), **ranks the
  pair**, and, only once every pair in their queue is done, **guesses each
  text's condition** with a confidence. The ranking is the analysis plan's
  fallback primary outcome; the guess moved off the rating form so it can't
  colour the ratings. Pairs are assigned per participant once both texts
  are in (*Assign all complete pairs*); rubric version `2`; new judge
  routes under `/api/judge/pairs` and `/api/judge/guesses`; the export's
  `text_judging.json` carries `pairs` (labels, rankings) and
  `condition_guesses` beside the per-text ratings. Platform migration
  `0020`. The Guide for Judges is rewritten to match.
- **The main task now ends at its task length** (Registered Report §2.4).
  Until now the clock and its two reminders were guidance and the
  participant ended the task themselves. Now, at the limit, the editor
  locks, the last saved draft is submitted as the text (even if empty,
  which is logged) and the session moves to the questionnaires; the
  server enforces it — an overdue session is ended when its page asks for
  it, and any attempt to change the task or its text after the limit is
  refused. **A study base is frozen once its session moves on**: the
  practice base after the tutorial, the task base after the task, so the
  archived base is the state at submission and is never edited afterwards.
  `study_texts.submitted_by` (platform migration `0018`) records whether a
  text was submitted by the participant or by the clock; it is in the
  export.

### Added

- **Seeded, concealed allocation** (Registered Report §2.1). A study can
  be given an allocation seed, once, before the first enrolment — meant for
  a team member who won't run sessions; the platform records who. The
  whole allocation list is then fixed by the seed (permuted blocks of four,
  regenerable and checkable against the list hash the page shows), and each
  participant's sequence stays **hidden from the session administrator
  until *Schedule session 1*** reveals it and issues both links. The seed
  never leaves the server through the API; the export's `allocation.json`
  carries the seed's hash, the list's hash and each participant's sequence
  letter, and the names-key side file carries the seed. Without a seed,
  enrolment works as before. Platform migration `0021`.
- **A study's maximum gap** between a participant's two sessions
  (`max_gap_days`, default 21, `0` = none). Not enforced: a pair outside it
  is flagged in the roster (*sessions more than N days apart*, *window
  closed*) and in the export, for the registered sensitivity analysis.
- **Screening covariates** recorded at enrolment — hands-on
  ontology-engineering experience, prior LLM-tool use, whether the person
  nominated a topic — as coded levels, exported in `participants.json`
  beside the code.
- **A protocol deviation log.** *Log deviation* on any session in the
  Study tab (technical failure, interruption, ended early, other, with a
  note), at the time; never edited or deleted. Closing a session as
  interrupted logs one, and so does the clock ending a task (`timed_out`,
  logged by the platform). `deviations.json` in the export, study-wide and
  per session. Platform migration `0019`.
- The welcome page's one condition-specific sentence: how the AI will
  behave (an ordinary assistant, or one that reads what you say as claims
  and points out where two may not both hold).
- **Every inference call now records its identity** — the model the provider
  *reports* having used (`response_model`; the requested name may lack the
  release date), the provider's `request_id`, and the `temperature` and
  `max_tokens` that were sent — in `turn_log` (base migration `0005`) and
  `usage` (platform migration `0017`). The temperature is now sent
  explicitly on every call (`ELENCHUS_TEMPERATURE`, default `1.0`) rather
  than left to the provider. A session's `integrity.json` lists its
  `requested_models` and `models_seen`, so a participant whose two sessions
  ran on different model versions can be found. The export manifest records
  `versions` — Elenchus, pyNMMS, DuckDB, platform schema, rubric and export
  format (now `3`). All of this is what the study's registration calls the
  model-stability protocol and its "frozen as" table.

### Fixed

- **The baseline condition could show the formal panes.** Whether the
  position and sequents panes are open is a preference stored in the
  browser, and the baseline condition only hid the badges that toggle
  them — so a crossover participant who opened a pane in their Elenchus
  session saw empty "Commitments" / "No sequents yet" panes in their
  baseline session on the same laptop, with no way to close them. The
  panes are now never rendered in the baseline condition, whatever the
  stored preference; the preference itself is kept for use outside a
  study. A static test (`tests/test_study_ui_guards.py`) pins this.
- **`elenchus serve --data-dir X` ran on the wrong data directory.** The
  registry is built at import time on `ELENCHUS_DATA` (default
  `./dialectics`); the flag changed only what the server *reported*, so
  it served, and migrated, the default directory's platform DB while
  logging `X`. The flag now re-points the registry before serving.
- **An empty `ELENCHUS_MODEL` was sent to the API as `model=""`** and every
  call failed with a 400. Empty now means the default, at the
  environment and at `Opponent()`.

## [0.8.4] — 2026-09-26

### Fixed

- **The server's own log lines never reached the journal.** uvicorn
  configures only its own loggers and nothing configured the app's, so
  every `logger.info` — the infrastructure ledger's old → new audit trail,
  each LLM call's tokens and latency, every alert, changes to a study's
  settings, the startup schema version — was dropped; only warnings got
  out, through Python's last-resort handler. `elenchus` now configures
  logging at startup: `INFO` when serving, `WARNING` for the one-off
  subcommands, `ELENCHUS_LOG_LEVEL` to override. The two `print`ed
  startup lines are gone (they are logged).

## [0.8.3] — 2026-09-25

### Fixed

- **The server kept every dialectic it had ever opened open until it was
  restarted.** The registry (`db/registry.py`) documented a bounded LRU of
  per-base DuckDB connections but never evicted anything; each open base
  holds ~10 MB, so a study that touches a hundred bases would have grown
  the process past what a 1 GB host has and been killed mid-turn. Bases
  are now closed when nobody is using them: after `ELENCHUS_BASE_IDLE_SECONDS`
  idle (default 15 minutes) and, beyond `ELENCHUS_MAX_OPEN_BASES` (default
  32), least recently used first — never one with a turn or a text save
  in progress, one pinned by the message route across its LLM call, or
  one looked up in the last minute. A closed base reopens transparently
  on its next use. Backups, study exports and integrity reports open each
  base only for as long as they read it. Every close is logged with its
  reason and idle time.


## [0.8.2] — 2026-09-19

### Security

- **The public "email me a login link" form emailed any address typed into
  it**, registered or not, without limit — by design, to avoid revealing
  which addresses are registered. Not revealing that is the job of the
  response (identical either way); it never required emailing strangers.
  Harmless while the mail provider is sandboxed; once it isn't, anyone
  could make the server send unsolicited mail from its domain, or flood a
  mailbox. A login link now goes only to an **active, registered account**,
  at most five times in fifteen minutes (`auth.magic_link_recipient`), as
  *forgot password?* already did. **Deploy this before turning on SES
  production access.**

### Documentation

- `deploy/ses-production-access.md` — the Amazon SES production-access
  request, ready to paste, with what to put in place first (this release;
  bounce and complaint notifications routed to a real inbox — today they
  go to a domain with no mailbox), the questions AWS tends to ask, and what
  to check once it is granted.

## [0.8.1] — 2026-09-19

### Fixed

- **An email that could not be sent failed silently.** A refused send (an
  unverified recipient in a sandboxed Amazon SES account, a rotated SMTP
  password) was logged and swallowed, so an admin with no access to the
  log believed an invitation had been emailed when it had bounced. Every
  message now goes through `email_service.deliver`: the System tab shows
  whether the last message was accepted — with the reason in plain words
  when it wasn't — a failure raises a `high` alert naming the recipient,
  issuing an invite reports `emailed: true / false / null`, and the
  Invites tab says in red when the email could not be sent (the invitation
  stays valid; pass the link on by hand). The failure alert is not itself
  emailed. Found on the live PoC, whose SES account is still in its
  sandbox.

## [0.8.0] — 2026-09-19

Self-serve operation. Platform schema 14 → 16 (`study_configs.task_minutes`,
`alerts`); applied automatically at startup — back up first, as for any
schema change.

Everything here serves one aim: that the person running a study — an
admin with no shell on the server — can do a complete run-through from the
dashboard and the docs alone.

### Added

- **A study's own task length.** *Length of the main task* in a study's
  setup (empty = the server default, `ELENCHUS_TASK_MINUTES`, else 60). A
  `TRAINING` study can run a five-minute task beside the real study's
  sixty; before, that took an environment change and a restart — and put
  the real study on the short clock meanwhile. Changes are logged; the
  value is in the export's `study_config.json`.
- **Download exports** from the Study tab (*downloads* beside a study):
  the data archive for any researcher; the **names key** (pseudonym map)
  as a separate link only an admin sees, behind a warning, each download
  logged. Exports used to sit on the server's disk with no way to fetch
  them short of `scp`.
- **System tab** (admin): the running release and schema, whether an AI
  key is set and will survive a restart, whether the server can send
  email, free disk, the server clock; the **alerts** the platform has
  raised; backups with **Back up now** (the route existed, with no UI);
  and the platform ↔ filesystem consistency check. It says plainly which
  problems need access to the server.
- **Alerts are kept in the database** (the newest 500) and shown in the
  System tab, whether or not alert email is configured — previously an
  admin without log access saw none of them, the daily spend alert
  included.
- **Guide for Judges** (`docs/judge-guide.md`) — what to send the panel
  with their invitation.

### Changed

- The **Study Runbook** is written for researchers *and* admins: which
  button and tabs each sees, an *If you are the admin* track (creating a
  judge's account, passwords, the names key, the before-and-after routine
  in System, costs), a list of the few things that still need server
  access, and a practice run that needs nobody's help.

### Fixed

- **An invite issued without an email could not be used.** The Invites
  form called the email optional, but the sign-up page never asked for
  one, so the invitee hit "This invite did not specify an email; please
  supply one" with nowhere to supply it. The sign-up page now asks the
  server what the invitation needs (`GET /api/auth/invites/{token}`) and
  shows an email field when it does; the Invites form no longer says
  "optional". Found by walking the runbook's practice run from a bare
  admin account — that walk is now a test (`tests/test_practice_run.py`).
- With no mail configured, *forgot password?* and *email me a login link*
  reported success and sent nothing. `/healthz` now reports
  `email_enabled`, and those forms say the server can't send email and
  point to an admin's reset link.

## [0.7.0] — 2026-09-19

A daily spend alert, and reconciliation with the LLM provider's own
books. Platform schema 13 → 14 (`provider_usage_daily`,
`provider_report_imports`); applied automatically at startup — back up
first, as for any schema change.

### Added

- **Daily spend alert.** After every recorded LLM call, today's spend
  (priced from tokens) is compared with a daily threshold — $25 by default,
  set in the Costs tab or with `ELENCHUS_DAILY_SPEND_ALERT_USD`, `0` = off.
  Crossing it sends a `high` alert; each further multiple sends a
  `critical` one, so a runaway (a client in a loop, a script on the message
  route, a far more expensive model) keeps announcing itself; nothing is
  repeated within a day or after a restart. Tokens on a model with no rate
  — spend the check can't see — send their own alert. The Costs tab opens
  with a banner while a day is over the threshold. Alerting only: nothing
  is ever cut off.
- **Reconciliation with the provider's own books.** `elenchus-provider-report`
  — run on an admin's **own machine**, with an Admin API key that never
  touches the server — fetches Anthropic's usage and cost reports into a
  figures-only file; *Import a provider report…* in the Costs tab uploads
  it. The reconciliation table then compares provider and platform over
  the days the report covers, per month and (click the month) per model —
  tokens as well as dollars — with a plain verdict: the books agree, the
  rate differs, the provider saw more usage than the platform recorded, or
  the report doesn't cover everything. An imported month supersedes a
  typed-in figure; a fresher report replaces an older one.
- `httpx` is now a declared dependency (it was already installed, as a
  dependency of the Anthropic SDK).

## [0.6.0] — 2026-09-19

An infrastructure ledger beside the measured LLM spend. Platform schema
12 → 13 (`cost_entries`, `cost_recurring`); applied automatically at
startup — back up first, as for any schema change.

### Added

- **Infrastructure ledger** in the Costs tab. Hosting, domain and email
  charges can't be measured the way tokens are, so an admin records them
  from invoices — a ledger that doesn't care who the host is, needs no
  billing credential on the server, and carries the invoice reference a
  grant report asks for. Entries take the invoiced amount and currency
  plus the US-dollar figure charged to the budget; a credit is a negative
  amount; nothing is ever deleted (a wrong entry is **voided**, with a
  reason, and drops out of every total); every write is logged, an edit
  field by field. **Recurring charges** (monthly / yearly) are a forecast,
  never counted as spend: they give the run-rate, a reminder when a past
  month has nothing recorded, and one-click entry of a month's charges as
  *estimated* entries to check against the invoice.
- **An infrastructure budget line** beside the LLM one
  (`PUT /api/admin/costs/budget` takes `llm_usd` and/or `infra_usd`), with
  a projection to the end of the period: recorded + expected but not yet
  entered + still to come from the recurring charges. The Costs tab's
  headline figures are now LLM + infrastructure, with the split shown.
- **LLM reconciliation.** Record what the LLM provider says a month of
  usage cost; the tab shows it next to the platform's computed figure with
  the difference. It is never added to a total — that spend is already
  counted from tokens.
- `elenchus costs` prints the infrastructure section and both budget lines.

### Changed

- The `budget` block of `GET /api/admin/costs` is now
  `{label, period_start, period_end, pct_period_elapsed, llm_usd, infra_usd,
  llm: {…} | null, infra: {…} | null}` (0.5.0 had the LLM line's figures at
  the top level). A budget stored by 0.5.0 still reads.

### Fixed

- `elenchus costs --days 0` printed the "All time" total twice.

## [0.5.0] — 2026-09-19

A cost dashboard for admins, and a way to change a person's role.
Platform schema 11 → 12 (`usage.purpose`); applied automatically at
startup — back up first, as for any schema change.

### Added

- **Costs tab** in the admin dashboard (`GET /api/admin/costs`, admin
  only): LLM spend month to date, over a 7/30/90-day or all-time window
  and all time; spend per day; by model (with the rate used); by purpose;
  failed calls and retry attempts; by account; and a **study rollup** —
  per study and condition, sessions finished and still to come, practice
  vs task share, the mean cost of a finished session, a projection for
  the outstanding sessions, and every participant session's tokens and
  cost. A **budget line** (`PUT /api/admin/costs/budget`: amount, period,
  label) shows spend against, say, a grant's LLM line, with a marker for
  how much of the period has passed. Display only — nothing is cut off.
- `elenchus costs [--days N] [--json]` prints the same report, for a grant
  file or a post-run record.
- **Change a person's role** from the Users tab (`PUT
  /api/admin/users/{id}/role`). Until now the only way to make someone an
  admin was to invite them as one; an existing account — a researcher who
  should now administer the platform — could not be promoted. The account
  keeps its id (and so its studies, enrolments and dialectics) and the
  change applies from the person's next request. Refused: your own role,
  demoting the last active admin, the platform's own identities, and any
  change to or from `judge` once judging work is assigned (it would
  unblind the ratings).
- `usage.purpose` (platform migration `0012`): what each LLM call was for
  — Elenchus turn, baseline turn, rolling summary, PDF-report summary,
  study report, simulation persona — so participants' turns can be told
  from platform overhead.

### Changed

- **Costs are priced when read, not when recorded.** Every figure — the new
  report, `/api/admin/usage`, the integrity report — is computed from the
  recorded token counts against the price table, at the rate in effect on
  the day of each call. Correcting a rate corrects the history; the
  `cost_usd` stored with each row is kept but no longer read.
- The price table is **dated**: a rate can carry an `effective_from`, so a
  provider's price change doesn't reprice earlier calls.
  `ELENCHUS_PRICING_JSON` accepts a list of dated rates per model. Model
  names are normalized before matching (`anthropic/claude-sonnet-4.6` →
  `claude-sonnet-4-6`).

### Fixed

- **Every current model was recorded as costing $0.** The price table
  predated the models in use — `claude-sonnet-4-6` (the deploy recipe's
  default), `claude-sonnet-5`, `claude-opus-5`, `claude-fable-5-1`,
  `claude-haiku-4-5` all had no entry — and an unknown model was silently
  costed at zero; `claude-opus-4-6` was listed at three times its price.
  The table now covers the current Claude models (checked 2026-09-19), a
  model without a rate is reported as **unpriced** — its tokens counted
  and shown, its cost left out — rather than as free, and because costs
  are now priced at read time the existing history is corrected too.
- **Three kinds of LLM call left no usage row at all:** the rolling
  context summary (every 20 messages), the PDF-report summary, and the
  simulator's LLM personas (whose docstring said their spend was tracked).
  All three are now recorded, labelled, and attributed to the account and
  dialectic they were made for.

### Documentation

- The public docs name the funder again. In July the wording was made
  conditional ("the planned study") while the award was pending; with the
  grant made (Alfred P. Sloan Foundation, G-2026-79650, to the Alliance for
  Data Science and AI) it now reads "the Sloan Foundation-funded study"
  throughout, and the grant number is given where a document formally
  introduces the study (the study guide, the runbook, the operations and
  cloud-deployment guides) and in the acknowledgements. The docs home page's
  description of the study guide also catches up with the design as built.
- `deploy/account-migration.md` — a checklist for moving a running PoC
  (box, data, DNS zone, domain registration, SES identity) into a
  dedicated project AWS account: one short downtime window, a rehearsal
  beforehand, a one-minute rollback, and no secret carried between
  accounts (the box gets a fresh master key and the LLM API key is
  re-entered in Settings — a path verified end to end).

## [0.4.1] — 2026-09-19

Partner institutions and the funder acknowledgement on the landing pages.
No schema changes.

### Added

- **Partner institutions on the landing pages.** A footer band on the
  sign-in page and the participant welcome / thank-you screens, and a
  strip at the foot of the home page — never inside the working
  interface, which stays identical in both study conditions. (A footer
  rather than part of the sign-in card: that column is ~320 px wide, where
  four logos wrapped into a cramped 2 × 2.) It is driven by `static/partners.json`: a partner
  with a `logo` file shows the logo (on a white plate, so it reads in the
  dark theme too); one without shows its name as a link, so the strip is
  presentable before any logo has been supplied. Adding a logo is a file
  drop in `static/logos/` plus a one-line edit — see
  `static/logos/README.md`. The service worker leaves both to the
  browser's revalidating cache, so an edit shows on the next load.
  Ships with ADSA, INDElab (University of Amsterdam), the Learning &
  Reasoning Group (Vrije Universiteit Amsterdam) and Old Dominion
  University as names — universities written out in full, and named in a
  caption under a lab's logo; **logos to be supplied by the
  organisations**.
- **Funder acknowledgement** under the strip, in the README and on the docs
  home page: "This work was supported by a grant from the Alfred P. Sloan
  Foundation to the Alliance for Data Science and AI (G-2026-79650)." The
  app's copy lives in `partners.json` (`funding`), with the foundation's
  name linked; the sentence is pinned word for word in
  `tests/test_partners.py`, which also checks all three copies agree.
  ADSA appears under its current name, the Alliance for Data Science and
  AI, linking to its current site.

## [0.4.0] — 2026-09-19

The pilot redesign. The study now compares **what participants write** —
a short prose introduction to a topic, in their own words — rated by a
blinded expert panel; formal analysis (NMMS, RDF) moves offline, so the
platform captures everything that analysis will need. Adds topics, a
writing pane, one-step counterbalanced enrolment, absolute rating of
texts, and a research capture log; fixes `/derive` under pyNMMS ≥ 0.6.2.
**Upgrading:** platform schema 8 → 11 and per-base schema 2 → 4 migrate
automatically on start (forward-only — back up first); study export
format is now `2`; run the server with `TZ=UTC`.

### Added

- **Blinded rating of the participants' texts.** The expert panel now
  rates what participants actually wrote, with **absolute** ratings per
  text on four dimensions — coverage, correctness, concision, and whether
  the reasoning holds together (1–7) — plus an optional note and the
  blinding check (which way of working does the judge think produced the
  text, and how confident are they). The rubric is versioned in
  `text_judging.py` and stamped on every rating. A researcher assigns
  "every submitted text" to a judge (`POST
  /api/admin/study/{id}/text-assignments`) — idempotent, so it can be
  pressed again as sessions finish — and each judge meets the texts in
  their own random order. The judge's view (`GET /api/judge/texts/{id}`)
  carries the topic, the brief, the text and the rubric, and nothing about
  the condition, the participant, the session, or even the text's id.
  Ratings are validated strictly and rejected whole; a judge may revise,
  and every submission is kept (the newest counts), with the time the
  form was open. The export gains `text_judging.json` — unblinded, the
  analysis set. New judge screen and a researcher panel (assign, panel
  progress, submitted texts); the paired-structured-report flow remains
  as a labelled legacy section. Platform migration `0011`. The pilot
  simulation now rates texts instead of generating and pairing reports
  (one fewer LLM call per session in `--driver llm` rehearsals).
- **Participant enrolment for the crossover design.** A researcher sets a
  study up once — its two topics and the minimum gap between a
  participant's sessions (`PUT /api/admin/study/{id}/config`) — then
  enrols a *person* (`POST /api/admin/study/{id}/participants`), which
  issues **both** of their session links in one step, each carrying its
  condition and topic. Which condition and which topic come first is drawn
  by **permuted-block randomization** over the four order × topic cells,
  so the cells stay balanced throughout recruitment and the next
  allocation isn't predictable; a replacement can be placed by hand, and
  sits outside the blocks. Each participant gets a code (`P01`, …) that
  links their two sessions in the export (`participant_code`, `period`,
  allocation in `session.json`; a name-free `participants.json` and
  `study_config.json`; names only in the pseudonym file kept beside the
  archive). A participant's **second link stays shut** until their first
  session has ended and the study's gap has passed, with a message saying
  when it opens; resuming a session is never blocked. Researchers can
  close an abandoned session as `interrupted`
  (`POST /api/admin/study/sessions/{id}/interrupt`) so it doesn't hold the
  second one up. The Study tab gains study setup, one-click enrolment and
  a roster (both sessions per person, status, text submitted, copy-link,
  balance across cells). Platform migration `0010`; export format `2`.
- **Writing pane: the participant's own text is now the study's judged
  artifact.** Each participant token can carry a topic (`topic_title`,
  `topic_brief`); the task base is named after it, so the Elenchus
  opponent sees it as the dialectic's topic, and the baseline assistant is
  told it in its system prompt. During the tutorial and the main task a
  pane beside the dialogue — identical in both conditions — shows the
  topic, the brief and the standing task instruction, and holds an editor
  that autosaves. Every distinct draft is kept as a timestamped snapshot
  (`text_snapshots`, migration `base/0004`); pastes are logged by **length
  and time only**, never content, along with soft-timer warnings shown
  (`editor_events`). An elapsed clock anchored to the server gives **soft**
  time guidance — a warning ten minutes before `ELENCHUS_TASK_MINUTES`
  (default 60) and again when it is up; nothing is cut off. FINISH SESSION
  now submits the text (`POST /api/study/session/finish`, stored in
  `study_texts`, migration `platform/0009`, written once) and the task
  cannot be left without one. The study export gains `text.json`,
  `text_snapshots.json` and `editor_events.json` per session, and the
  session's topic. The pilot simulation writes, pastes, probes the
  no-text guard and finishes.

- **Research capture log.** Two append-only per-base tables (migration
  `base/0003`) record what the live tables don't keep, so formal analysis
  can be done offline from captured data alone. `turn_log` has one row per
  LLM exchange in either study condition — the respondent's message,
  exactly what the LLM was shown, its **verbatim output** (the transcript
  only keeps the cleaned prose), which parse-recovery path was used, the
  parsed payload, the dialectical state before and after, the system
  prompt's name and SHA-256, and model / latency / tokens — and also
  records exchanges whose LLM call **failed**, which previously left no
  trace. `state_events` has one row per state transition (commit, deny,
  retract, refine, tension proposed / accepted / contested, Phase B acts)
  with its source (`opponent`, `ui` button, or `direct`), the turn that
  caused it, the prior position it overwrote, and whether it was applied,
  a no-op, or dropped (e.g. by the Phase B firewall). Events are written
  inside the `DialecticalState` mutators, so the opponent, the UI action
  routes, the CLI and the scripts are all captured. Both tables are in the
  study export (`turn_log.json`, `state_events.json`, actor ids
  pseudonymized) and summarized under `capture` in the integrity report.

### Changed

- Minimum pyNMMS is now 0.6.2 (the first release with quoted atoms).
- `MaterialBase.derive_with_trace` returns an Elenchus `DerivationResult`
  (`derivable`, `trace`, `depth_reached`, `cache_hits`) rather than
  pyNMMS's `ProofResult`, whose `trace` changed from a field to a
  read-only property across the supported pyNMMS range.
- The baseline condition's system prompt describes the actual task (the
  expert is writing a short introduction in an editor the assistant can't
  see) instead of calling the conversation transcript the deliverable.
  **Study-design wording — review before the pilot.** The Elenchus
  opponent's prompt is unchanged.
- Participant-facing copy (briefing, post-task screen) rewritten for the
  writing task; baseline participants no longer see Elenchus wording
  ("Opponent is considering…", "commit, deny, respond to tensions…") in
  the chat box.
- `GET /api/study/session` and the routes that return a session no longer
  include the participant's token; the export's `session.json` omits it
  too.

### Added (operations)

- `/healthz` reports the running code's `version`, and
  `elenchus.__version__` now reads the installed distribution's version
  (it was a stale hard-coded `0.1.0`) — so a deploy can be verified to
  have actually restarted onto the new release.

### Documentation

- **Running a Study** rewritten for the design as built (topics, enrolment
  and counterbalancing, the writing pane, what is captured, blinded text
  rating, the export's contents), and a new click-by-click **Study
  Runbook** for the person running sessions, with a troubleshooting table
  and a practice run. The operations guide now says to run the server in
  UTC, and why.

### Fixed

- **A participant opening their second link early was told the wrong
  time** on any server not running in UTC. DuckDB fills plain `TIMESTAMP`
  columns in the server's local zone, and the opening time was labelled
  "UTC" as if it weren't. It is now computed as a true instant (exact
  across DST changes too) and shown to the participant — and in the roster
  — in the viewer's own time zone. An early second link also no longer
  falls back to the browser's leftover first-session cookie, which landed
  the participant on a bare "finished" screen with no explanation. The
  export's manifest records the server's zone (`server_timezone`).
- The Judging tab listed judges through the admin-only user list, so it
  failed for researcher accounts. It now uses a researcher-accessible
  `GET /api/admin/study/judges`.
- **Researcher accounts could not reach the Study or Judging tabs.** The
  dashboard button and view were gated on `admin`, although the study
  routes themselves have always allowed researchers. Researchers now get
  a STUDY button and a dashboard showing the Study and Judging tabs only.
- Derivability checks work again with pyNMMS ≥ 0.6.2. That release made
  the atom grammar strict (identifiers, `C(a)`, or quoted `<...>` only),
  so building the reasoner raised `ValueError` for every real dialectic —
  whose atoms are natural-language sentences — and `POST …/derive` and the
  CLI `/derive` failed (HTTP 500). Only on-demand derivability was
  affected; the dialectic flow never builds the reasoner. `material_base.py`
  now quotes every atom as `<...>` at the pyNMMS boundary (percent-escaping
  `<`, `>` and `%`, so propositions like "PaO2/FiO2 < 300 mmHg" are safe)
  and unquotes proof traces on the way back. DuckDB still stores the plain
  sentence: no schema or data change.
- `/derive` query sentences may mix pyNMMS connectives (`~ & | ->`,
  parentheses) with natural-language propositions: a sentence that is
  verbatim a known atom is that atom, `<...>` quotes a proposition
  verbatim, and any other run of text between connectives is a
  proposition — so identifier-style queries (`A -> B`) behave as before. A
  stored proposition that itself contains syntax characters must be quoted
  inside a larger sentence; leaving it bare is reported as an error rather
  than silently parsed as syntax.
- A malformed `/derive` query now returns HTTP 422 with an explanatory
  message (and the CLI prints it) instead of a 500 / REPL crash — including
  a query nested deeply enough to exhaust the parser's recursion (sentences
  are capped at 2000 characters and 100 negations/parentheses). Malformed
  queries raise a dedicated `QuerySyntaxError`, and only that is reported
  as the caller's mistake: a `ValueError` from inside pyNMMS is a server
  fault and surfaces as a 5xx, rather than masquerading as a bad query.
  Every rejection is logged.
- Query sentences are handed to pyNMMS in its own canonical form. pyNMMS
  0.6.2 compares sentences as strings, so a redundant pair of parentheses
  (`(A) |~ A`) answered False there while answering True on later releases.
- A padded quote (`< A >`) resolves to the known atom `A` instead of
  silently becoming a different, unknown atom.
- The service worker served the HTML shell cache-first, so a browser that
  had visited before kept running the **old frontend after a server
  upgrade**. The shell is now network-first (cache only as the offline
  fallback); `CACHE_NAME` bumped to `elenchus-v3`.
- A reply arriving no longer pulls keyboard focus out of the writing pane.
- An opponent reply that was valid JSON but not an object (a bare string
  or list) no longer crashes the turn; it is treated as prose like any
  other unparseable reply.


## [0.3.3] — 2026-06-21

### Fixed

- The opponent's reply bubble no longer goes missing until reload. When a
  malformed envelope put its defect inside `new_tensions`, the json-repair
  recovery (0.3.2) salvaged the tension but dropped the trailing `response`
  prose — so the message route returned an empty `response`, the live UI
  appended nothing, and the reply only showed up on refresh (where the
  frontend re-derives it from the stored payload). The parser now salvages
  the `response` field directly when the structured parse loses it, so the
  route, storage, PDF, and live UI all agree. As a safety net, the frontend
  also shows a short placeholder when a turn returns only tensions/speech
  acts with no prose, instead of rendering nothing.

## [0.3.2] — 2026-06-21

### Fixed

- Opponent turns no longer silently drop their proposed tensions
  (sequents). The model frequently emits JSON with an unescaped `"` inside
  a long natural-language string value, which neither strict nor lenient
  `json.loads` can parse — so the turn's `new_tensions` were lost and no
  sequents appeared in the dialectic. Added a `json-repair` recovery layer
  after the strict-parse and brace-walk attempts; verified against real
  failing payloads that it recovers the structured envelope with tensions
  intact. New dependency: `json-repair`.

## [0.3.1] — 2026-06-19

### Fixed

- README links are now absolute (GitHub URLs) so they resolve on the PyPI
  project page and the docs site, not only on GitHub. In particular the
  MIT license badge no longer 404s on PyPI.

## [0.3.0] — 2026-06-19

Copyright holder reassigned to the **University of Amsterdam** (author
unchanged). Adds admin-managed persisted LLM settings and a full password-
reset flow; fixes the JSON-into-transcript and broken-invite-link bugs.

### Documentation

- New task-oriented guides on the docs site: **Administration** (roles,
  the four-tab admin dashboard, invites/accounts, users, cost/usage,
  audit, backups, alerting), **Running a Study** (conditions, participant
  flow, questionnaires, structured reports, blinded judging, export), and
  **Deployment** (local / production VM / cloud). MkDocs nav restructured;
  previously orphaned ops/study docs surfaced.
- Deploy docs and the AWS PoC scaffold install `elenchus>=0.2.0` from PyPI.

### Added

- **Password reset** (admin- and user-initiated), built to standard
  best practice. Self-service "Forgot password?" sends a one-time link
  (60-min TTL, rate-limited, no account enumeration); admin "Reset
  password" logs the user out and returns/emails a 24-h link. Reset
  tokens are stored only as SHA-256 hashes; completing a reset revokes all
  of the actor's sessions. New `must_change_password` flag forces a new
  password at next login, surfaced as "Reactivate + require new password"
  in the Users tab. Migration `0008_password_resets`. New password minimum
  of 10 chars on the reset/set paths. (Self-service delivery needs SMTP;
  admin resets work without it via the returned link.)
- `release.yml` GitHub Actions workflow: tag push (`v*.*.*`) builds,
  `twine check`s, publishes to PyPI via OIDC trusted publishing, and
  creates a GitHub Release with the artifacts.
- Participant **resume link**. The study token link now doubles as a
  resume link: re-clicking it while the participant's session is still
  live (non-terminal) re-issues a session cookie and routes them back to
  their current step — so a participant can pause and resume from another
  device or after losing their cookie, which the passwordless model
  otherwise made impossible. `POST /api/study/{token}` returns the live
  session with `resumed: true` instead of `410`; it still returns `410`
  once the session is terminal, or the token is voided/expired/out-of-window.
- Admin-managed, persisted LLM settings. An admin can set the model, API
  endpoint (base URL), protocol, and API key from the gear-icon Settings
  modal (`PUT /api/settings`), and they survive restarts: non-secret
  values are stored in `platform_settings`, the API key **encrypted at
  rest** (Fernet) via a new `secretbox` module keyed by
  `ELENCHUS_SECRET_KEY`. Persisted values override the environment at
  boot. New dependency: `cryptography`.

### Changed

- **Copyright holder reassigned to the University of Amsterdam** (LICENSE);
  the docs-site footer and a new README License section state it too.
  Bradley P. Allen remains the author (`pyproject` `authors`).
- Clearer auth screens. Each (sign-in / set-up-account / magic-link) now
  shows a heading saying which it is; arriving via an invite link hides
  the raw token field and frames it as "set up your account" (pick a
  display name + password). The admin Invites tab spells out what the
  recipient does and that they sign in afterwards with email + password.

### Security

- `GET`/`PUT /api/settings` are now gated by `require_admin` (previously
  unauthenticated — any caller could change the model/key/endpoint). The
  endpoint never returns the key value; the modal is admin-only in the UI.

### Fixed

- Raw JSON no longer leaks into the dialogue. The opponent's response
  parser now uses `json.loads(strict=False)`, tolerating the literal
  newlines models emit inside a multi-paragraph `response` (strict JSON
  rejected them, dumping the whole `{speech_acts, new_tensions, response}`
  envelope into the transcript). The server now also stores the clean
  `response` prose — not the raw JSON — so reloads, the PDF, and summaries
  read cleanly without re-parsing; and the frontend salvages the
  `response` field from any envelope already stored.
- Emailed invite link now targets the SPA root (`/?token=`) instead of a
  non-existent `/signup` route, so the link in the invitation resolves.

## [0.2.0] — Multi-user platform, operational tooling, and the study harness

The single-user install becomes a multi-user **platform** with
authentication, invite-only signup, and per-actor data scoping; gains the
**operational tooling** to run it in production (cost tracking, alerting,
integrity/audit, backups, health); and ships the complete **Sloan study
harness** (participant flow, two conditions, questionnaires, structured
reports, blinded judging, pseudonymized export). Backwards-compatible
upgrade path via `elenchus migrate-legacy`. 122 → **734 tests**.

> The Sloan study's Elenchus condition uses the speech-act vocabulary
> `{COMMIT, DENY, ACCEPT_TENSION, CONTEST_TENSION, RETRACT, REFINE}` only.
> The Phase B theory-articulation acts (`ASSERT_IMPLICATION`,
> `INTRODUCE_BEARER`, `RETRACT_IMPLICATION`) are **firewalled off by
> default** and require `ELENCHUS_ENABLE_PHASE_B=1` to enable.

### Platform & auth

- **Auth**: bcrypt password hashing, HTTP-only SameSite=Lax session
  cookies (30-day TTL), magic-link login, `/api/auth/{login,logout,
  signup,change-password,magic-link,magic/{token},me}` routes.
- **Platform DB**: `platform.duckdb` carrying `actors`, `auth_sessions`,
  `magic_links`, `invites`, `bases`, `sessions`, `platform_settings`,
  held open by `DBRegistry` for the server's lifetime.
- **Invite-only signup**: admins issue invites with role + optional
  recipient email; signup consumes the token and creates the actor in one
  atomic step. Magic-link tokens are single-use, atomically consumed.
- **Per-actor data scoping**: dialectic files live at
  `bases/{actor_id}/{name}.duckdb`; non-owners get 404 (not 403) on
  cross-actor URL manipulation.
- **Admin dashboard**: a four-tab in-browser view (Invites, Users, Study,
  Judging); `<AuthGate>` shell swaps in Login / Signup / MagicLink on 401.
- **Actor lifecycle**: `PUT /api/admin/users/{id}/{deactivate,reactivate}`
  (revokes sessions in the same transaction; cannot deactivate yourself or
  the last active admin).
- **Migrations**: numbered, forward-only SQL migrations under
  `src/elenchus/migrations/{platform,base}/` with a runner; the base v2
  migration future-proofs the schema (contributor/actor/case scoping,
  provenance, a `cases` table) for multi-respondent features.
- **Session-keyed API**: `/api/sessions/{id}/*` as the primary surface,
  with `/api/dialectics/{name}` retained as a thin alias.

### Operations (Phase C)

- **Cost tracking**: every LLM call recorded (model, tokens, latency,
  status, cost); `GET /api/admin/usage` rollup; per-model rates in
  `pricing.py`, overridable via `ELENCHUS_PRICING_JSON`.
- **Alerting**: console + optional email channels with severity filtering
  and dedup (`ALERT_EMAIL_TO`, `ALERT_EMAIL_MIN_SEVERITY`,
  `ALERT_DEDUP_MINUTES`).
- **Integrity & audit**: `GET /api/admin/integrity[/{base_id}]` and
  `elenchus audit` / `GET /api/admin/audit` report per-base content and
  platform↔filesystem drift.
- **Backup**: `POST /api/admin/backup` (`EXPORT DATABASE`, MVCC-safe,
  timestamped tar.gz, retention) + `scripts/backup.py` cron entry point.
- **Health**: unauthenticated `GET /healthz` surfacing `llm_configured`
  and `phase_b_enabled` for uptime monitors.
- **Resilient LLM client**: error classification + retry, with graceful
  failure surfaced in the UI.

### Study harness (Phase D)

- **Participant tokens**: single-use, passwordless study links
  (`POST /api/admin/study/tokens` → `POST /api/study/{token}`), scoped to
  a study + condition with an optional scheduling window.
- **Session state machine**: briefing → tutorial → active → post_session
  → surveyed → complete (with expired/interrupted), routed server-side so
  the flow is safe on a shared machine.
- **Two conditions**: `elenchus` (Socratic opponent with tensions/speech
  acts) vs `baseline` (plain assistant chat), enforced at message time.
- **Questionnaires**: NASA-TLX, SUS, TIAS, and the custom EEQ, strictly
  validated and version-stamped (`INSTRUMENT_VERSION`).
- **Structured reports**: a condition-agnostic LLM report per session
  (Domain / Atomic statements / Implications / Notes).
- **Blinded judging**: matched report pairs in randomized A/B slots,
  multi-judge assignment, five rating dimensions plus a condition-guess
  blinding check.
- **Per-study export**: analysis-ready pseudonymized archive with the
  identity (pseudonym) map written **separately**, never inside it.
- **Simulation harness**: `elenchus sim` drives the full study flow
  (scripted or LLM personas) including the access/auth probes.

### Changed

- All `/api/dialectics/*` routes now require authentication.
- The LLM message route is `async def` (AsyncAnthropic / AsyncOpenAI) with
  a per-base `asyncio.Lock` serializing the apply phase; platform
  migrations run at FastAPI lifespan startup.
- The default `SLOAN_SYSTEM_PROMPT` omits the Phase B acts; the Phase B
  prompt is used only when `ELENCHUS_ENABLE_PHASE_B` is set.

### Fixed

- Wheel build: removed a redundant `force-include` that double-added
  `migrations/` files and aborted every hatchling wheel build — the
  reason PyPI had been stranded at 0.1.1.

### Tests

- 122 → **734** passing. New suites cover auth, invites, platform DB,
  cross-actor authorization, per-base schema, legacy migration, backup +
  retention, audit, deactivation, the Phase B firewall, cost / alerting,
  the study state machine, questionnaires, judging, and export.

## [0.1.1]

Initial single-user PyPI release.
