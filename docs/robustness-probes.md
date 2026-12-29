# Trying to Break It

For the person who will run the study, **after** the
[practice run](study-runbook.md#practice-run): a list of things to do
to the system on purpose, what should happen, and where to look to see
whether it did. Everything here is done from a browser, as an admin or
researcher; nothing needs the server.

The point is not to find that it works. It is to find where it
doesn't — before a participant does.

## Ground rules

- **Only on the practice site, never with real participants.** Make a
  study of your own for this (`PROBE-1`, `PROBE-2`, … — one per
  session of probing), so that `TRAINING` stays as you left it and the
  real study's data is never mixed with experiments. Practice sessions
  cost real money — about two dollars each — and that is fine; it shows
  up under *Studies* in the Costs tab.
- **Two windows.** Your own window for the dashboard, and a **private /
  incognito** window for the participant or judge. Two private windows
  (or two browsers) when a probe needs two people at once.
- **Write down what you did as you go**, with the participant code, the
  session number and the time. The system records the session in great
  detail; matching its record to what you did is how a finding gets
  confirmed.

### What "robust" means here

A probe passes when all of these hold; any one failing is a finding:

1. **Nothing is lost.** Text, turns and decisions survive whatever you
   did to the browser or the connection.
2. **Nothing lies.** When something fails, the person is told so in
   plain words (the messages in [section 7 of the runbook](study-runbook.md#7-when-something-goes-wrong)),
   never a spinner forever or a silent success.
3. **Nothing leaks.** A judge can't learn who wrote a text or how; a
   participant can't see another's.
4. **There is a way back.** The runbook has a step for it, and the step
   works.
5. **It was captured.** The export shows the failure or the recovery,
   not just the happy path (see [What was captured](#what-was-captured)).

### Recording a finding

Whatever you and the study lead agree on — an issue on the repository, a
shared document — each finding wants the same five things:

> What I did · What I expected · What happened (the exact words on
> screen) · Participant code, session number, time · How often (once /
> every time)

Include what the export says about it if you looked (the file name and
the line).

## The participant's session under bad conditions

Enroll a practice person and work through session 1 as them.

| Do | Expect | Look |
|---|---|---|
| Send a message, and **reload the page** while the AI is still answering | Either the reply is there when the page comes back (the server finishes the turn without you), or the whole exchange is absent and you send it again. Never a half-applied turn: a message with no reply, or a reply whose buttons don't work. | Transcript on screen; later `turn_log.json` has one row per exchange |
| Type two sentences in the text box, then **close the browser entirely**; open the same link | You are back in the task with the text and the clock where they were | *Session* still `active` in the Participants list |
| Open the link **on a phone** | Usable: you can read, reply, write, finish | — |
| Open the same session in **two tabs** and type in both | No error, and the later save wins; nothing corrupts | `text_snapshots.json` shows both |
| Paste a long block of text into the box | Accepted (or a clear message if there is a size limit); the paste is recorded by length only | `editor_events.json` has a `paste` with a length, no content |
| Send an empty message; send a very long message; send `{"speech_acts":[]}` | A sensible refusal or a normal reply — never a crash | — |
| Let the clock **run out** on a five-minute task, with the tab open | The reminder appears; at five minutes the editor locks and the screen says *Time is up*; the text as it stood is submitted | `text_snapshots.json` ends with a `timeout` row; the session is `post_session` in the list |
| Let the clock run out with the **tab closed**, then reopen the link | The same: you land past the task, not in it. The clock is the server's, not the browser's | Same |
| Send a message, or type, in the **last seconds** before the limit | Either it lands before the limit or it is refused with *Time is up*; nothing lands after | `turn_log.json`, `text_snapshots.json` timestamps |
| From your researcher window, press **Pause clock** while the participant window is mid-sentence | Within a few seconds the participant window says *Session paused*; the clock stops; nothing can be typed or sent. What was typed just before is still there after you **Resume clock** | The row says *PAUSED* with the pause's length counting; afterwards `clock.json` has the pause with its seconds |
| Leave the clock **paused for longer than the whole task**, then resume | The task has not ended; the participant's clock is where it was when you paused | Session still `active` |
| While paused, in the participant window, **reload** and try to send a message or finish | The pause screen comes back; nothing is sent or submitted | `turn_log.json` has no turn inside the pause |
| **Give back time**: more than half the task; then one minute with a cause | The first is refused with the protocol's reason; the second steps the participant's clock back a minute within a few seconds | The row shows *1 min given back* and a deviation with its length; `clock.json` and `deviations.json` agree |
| Let the clock run out **while paused** | It can't: the time is never up during a pause | — |
| Press **Finish session** with the box empty | Refused with a message; the session stays `active` | — |
| Press **Finish**, cancel at the confirmation, keep working | Nothing was submitted | Text still editable |
| Press **Finish** while the AI is mid-reply | The text is submitted and the session moves on; the in-flight turn either completes or is logged as failed | `turn_log.json` |
| With the session open, **turn off the connection** (wifi off, or flight mode) and reload; then do the same with the participant's own page | Within about 15 seconds: *Elenchus could not be reached* (or *Your study page could not be loaded*) and **TRY AGAIN** — never a sign-in page, never *This link isn't valid*. Turn the connection back on and press it: you are back where you were | — |
| After finishing, **open the link again** | "This study link has already been used." — not the task | — |

## Links and gating

| Do | Expect |
|---|---|
| Open **session 2's** link before session 1 was started | Told to do session 1 first; the Participants list says *waiting: session 1 not started* |
| Open session 2 while session 1 is at `tutorial` or `active` | Told session 1 is still open; the list says *waiting: session 1 still open* |
| Set the study's gap to 48 hours, finish session 1, open link 2 | Told the moment it opens — **in your time zone** in the list, in the participant's on their screen. Set the gap back to 0 and try again: opens immediately |
| **Void** a link from the list and open it | Refused; the list shows `voided`. Void the *first* link of a pair: does the second still open? (It should — a voided first token doesn't hold the second.) |
| Open one link in **two browsers** at once | Both show the same session; no second session is created |
| Close an in-progress session with **Close as interrupted**, then open its link | Refused; the list shows `interrupted`; **everything captured so far is in the export** |
| In a study with a **consent form**, open a participant's **session link before** their consent form is in | Refused, with a sentence telling them to complete the consent form; nothing is used up — the same link works once the form is in | Their consent line says *not given yet* |
| Open **their link** in a private window: try to submit the consent form with a required statement unticked, then with no name | The button stays greyed; nothing is recorded; neither session can be started | Line unchanged |
| Complete the consent form, then **open their link again** — and try to change an answer | It says *Completed ✓*; *show your copy* shows what was agreed; there is nothing to change | — |
| Press **Ask again** on someone who has consented, then open their link | **The same link** shows the form again, and the next session says it opens once the form is completed. A session **already under way** is not interrupted | The line says *not given yet — asked again*; **Read the form** lists both times they were asked |
| As a judge who has not finished rating, look for the coverage checklist anywhere | It is nowhere: not on the rating form, not in the queue | *Panel progress*: `checklists 0 / n` |
| After the checklist pass is open and your queue is done, try to change a rating or a ranking; as staff, try to assign another pair | Both refused, with the reason | Nothing changes |
| As a participant with one session still to do, open your link and look for your material | There is none yet: *Your material* appears only when your last session has ended | No *release* line yet |
| In your review, strike out passages and withhold an item, save, reload, change your mind, save again | The page shows exactly what you last saved; every change takes effect | The *release* line's counts follow; it never says which items |
| As a researcher, try to open *Open release*; as an admin, build one while a review is still running | The card is not there for a researcher. For an admin the button says **Build a partial release** and the confirmation says how many are still in their 14 days | The built file's `manifest.json` has `"complete": false` and lists them |
| As a researcher (not an admin), try to **erase** a participant's data; as an admin, try with the wrong code, or in lower case | Refused each time, with the reason; nothing is removed and nothing is logged | Row unchanged |
| Record a withdrawal with the data kept, then open the participant's link and both session links | The page says they have withdrawn; neither session opens or resumes | *WITHDREW — data kept*; the session is `interrupted` |
| Erase a participant who has finished both sessions and been rated; then look for anything of theirs | Their texts say *erased* in Judging and cannot be assigned; their pair is gone from every judge's queue (what a judge had rated is kept, and still counts in *Panel progress*); their name is gone from the roster; the other participants are untouched | *WITHDREW — DATA ERASED*; the Withdrawals box lists the counts; earlier archives are gone from **downloads** |
| On their page, look for what the session will be about; change a character of the link | The page gives each session's number and nothing else — no topic, no condition, no name. A changed link says it isn't valid | — |
| Open their link while session 1 is under way in another window, then after it has ended | *Continue session 1* returns to the same place; afterwards session 1 says *Completed ✓* and session 2 has *Start* (or the time it opens) | — |
| Look for the **name typed on a consent form** in an export and in its names key | It is in neither: the export has only the choices, under the code | `participants.json` → `consent` |
| In a study with an **allocation seed**, enroll someone and look for their order or their links anywhere — the roster, the balance line, the export | Nothing until you press **Schedule session 1**; then the order and both links appear, and the export's `allocation.json` gives their sequence letter |
| Try to set the seed **twice**, or after someone is enrolled | Refused, with the reason |
| Make a **typo in a topic** after someone is enrolled, then enroll another | The first keeps the old wording; the new one gets the new. (The runbook says: tell the study lead first.) |

## When the AI fails

This is the one fault you can inject yourself. It affects everyone using
the site while it is in place, so do it on the practice site only, and
put it back.

1. As admin, open the gear-icon **Settings** and change the model name
   to something that doesn't exist (`claude-nonexistent`). Save.
2. As a participant, send a message. **Expect:** one of the messages in
   runbook section 7 (*Couldn't reach the AI service…*, *Something went
   wrong…*), the text you had typed still there, the clock still running.
3. Send another. Reload. Send another. **Expect:** the same, every time;
   never a blank reply that looks like success.
4. **System** tab → *Alerts*: an alert for the failure, with the time.
5. Put the model name back. Send a message. **Expect:** a normal reply,
   and the conversation continues from where it was — the failed
   attempts are not in the transcript.
6. Later, in the export: `turn_log.json` has a row for **each failed
   attempt** with `outcome: llm_error`, and the Costs tab's *waste*
   figure counts them.

Also worth doing once: enroll two practice people, note which
**condition** each has first, and do a session in each. In the
*elenchus* condition the AI proposes tensions, each with two buttons,
*Yes, that follows* and *No, it doesn't follow*; in *baseline* it is an
ordinary assistant and there are none. The writing box, the clock and the
questionnaires are the same in both — if you can tell the conditions
apart from anything **other** than the conversation, that is a finding (a
judge must not be able to).

## Two at once

| Do | Expect |
|---|---|
| Two practice people in two private windows, sending messages at the same time | Both get replies; neither sees the other's conversation; both sessions progress in the list |
| A judge rating a text while a participant is mid-session | Both work |
| **Export** the study while a session is in progress | The export completes; the in-progress session is in it as far as it got |
| **Back up now** (System tab) while a session is in progress | The backup appears in the list; the participant notices nothing |

## The judge

Sign up as the judge from an invitation, assign the complete pairs, and:

| Do | Expect |
|---|---|
| Look at everything on the judge's screens for a clue to **who wrote a text, in which condition, or when** | Nothing: only the two topics, the two texts and the forms. The pair ids are your own; do the *A*/*B* labels or the order tell you anything? |
| Assign pairs to a judge **before** a participant has finished session 2 | That participant isn't offered yet; they appear once both texts are in, and pressing the button again adds exactly them |
| Rate one text of a pair, **reload mid-form** | The unsaved form is gone (a pair is saved only on the button); nothing else changes |
| Try to submit with a dimension unrated, a sentence missing, or no choice of the better text | The button stays grey until all of it is there |
| Submit a pair, reopen, **revise** a rating and the ranking | Both versions are kept; the newest counts. `text_judging.json` in the export shows the history for the ratings and the rankings |
| Press **assign** twice for the same judge | No duplicates — the second press adds nothing |
| A second judge on the same pairs | Their queue is in a **different order**, and the same two texts may carry the **other** labels |
| Look for the *one last step* box before the queue is done | It isn't there; it appears when every pair is done, and the guesses it asks for are per text, each shown again above its question, with a confidence |
| Give a guess, come back, change it | The newest counts; both are in `condition_guesses` in the export |
| As the judge, look for any way into the study side — a button, a menu, a URL | There is none; anything you find is a finding |

## What was captured

After any of the above, **Export** the study, press **downloads**, open
the archive and find the session under `sessions/`. Check the record
against what you did:

- `transcript.json` — every exchange you had, none you didn't.
- `turn_log.json` — one row per exchange **including the failed ones**
  (`outcome`), with what the AI actually returned (`raw_text`).
- `state_events.json` — every accept, contest, retract and commitment,
  with `source` (`opponent` or `ui`) — did the button you pressed
  produce an event?
- `text_snapshots.json` — the drafts, ending with the one marked
  `submit`; `editor_events.json` — your pastes (length only), the
  reminders you saw, and each time *Finish* told you the AI had not read
  your latest text.
- `integrity.json` — under `capture`, **`uncaptured_assistant_turns`
  must be 0**. Any other number means an exchange whose raw output
  can't be recovered, which is a finding in itself. In the Elenchus
  session, `opponent_replies.prose_only` should be 0: anything else is a
  turn where the AI answered without its structured reply (no claims or
  tensions recorded), and the roster's to-do list will have named it.
- `surveys.json` — the questionnaires you filled in, each with the
  `instrument_version` it was given under: four after session 1; after
  session 2 also `eeq_c`, the comparison of the two.
- `clock.json` — every pause and every minute given back; the text's
  `active_elapsed_seconds` in `text.json` should be the time you actually
  worked, not the time on the wall.
- `session_log.json` — the log you saved for the session, and any
  correction, with your account as an `R-…` pseudonym and no name.
- `text_judging.json` (at the top of the archive) — every rating with its four sentences, every ranking with which text each judge saw as *A*, every guess; all unblinded.

Then, as admin, download the **names key** once, confirm it maps the
pseudonyms in the archive to the accounts you used, and **delete your
copy**.

## Money and alerts

| Do | Expect |
|---|---|
| **Costs** tab → *Studies* | Your probe study, its sessions by condition, a cost per finished session in the range the study lead told you |
| Set the **daily spend alert** to `$1`, do a couple of turns, look at **System** → *Alerts* | An alert for crossing the threshold; press *Reset* afterwards to go back to the default |
| Enter a **budget** and an infrastructure charge, then void the charge | The bars move; the voided entry stays visible but is no longer counted |

## The admin side

| Do | Expect |
|---|---|
| Change a **judge's role** once texts are assigned to them | Refused, with a reason |
| Change **your own** role, or the **last admin's** | Refused |
| **Revoke** an invitation and open its link | Refused; the row says `expired` |
| Issue an invitation **without an email**; open it | Sign-up asks for the email |
| **Reset password** for a practice account and use the link | Works once; the second use is refused |
| **Deactivate** the practice judge, then sign in as them | Refused; their ratings are still in the export |
| On your home page, look for **anyone else's dialectic** — a participant's task or practice record, another account's | Not there: your list is your own, as an admin too |
| With a practice participant mid-task in a private window, put `/api/dialectics/` plus their task's name into the address bar of **your** admin window | *Not found* — the answer anyone who isn't its owner gets |
| After a practice session is complete, reopen its link and try to change anything in its record | You are past the task; nothing can be changed, by the participant or by you |
| In the tutorial or the task, try to send a message **before** writing anything | The message box is locked and says why; the writing pane counts words and sentences and *Begin dialogue* stays grey |
| Write one line and press **Begin dialogue** | Refused with the minimum in plain words (fifty words or three sentences; twenty or two in the tutorial) |
| Write enough, press **Begin dialogue**, then reload | The first reply is about your draft; after the reload the folded *Your first draft* is the first thing in the conversation and the box is open |
| Edit the text, then send a message | What the AI says fits the edited text, not the earlier one (it is shown the draft as last saved, and a message saves first) |
| Edit the text mid-conversation, with half a message typed in the message box, and press **Send my changes** | The button appeared with the edit; the AI responds to the edit; your half message is still in its box; the button is gone until you edit again |
| In the Elenchus session, add a sentence and delete another, then send; then only fix a comma and send | A line under each reply says what was recorded from the text — a claim added and one withdrawn, then *no claims changed*. **Reload**: the lines are still there. In the baseline session there is no such line |
| Edit the text and press **Finish** without sending | The confirmation says the AI has not read your latest changes and how to send them first; *Cancel* leaves everything as it was |
| Press **Begin dialogue** with the connection off, then turn it back on and press it again | An error you can read the first time; the second press works, or shows the conversation if the first had got through after all. Never a locked page |
| **Dialectics** → search for a word that only appears *inside* someone's dialogue | Nothing: the search covers names and owners, never what was written |
| **Dialectics** → **View** on another account's dialectic, and submit with no reason, then a three-letter one | Refused both times; nothing is shown and nothing appears in the access log |
| Give a real reason and view it; look for any way to type, accept, contest, retract or delete | There is none: the view is read-only |
| In the viewer, take the **PDF** and the **Records**; then open **Access log** | Three entries — view, pdf, records — with your name, the owner, the time and your reason; the same three under *Content access* in **System** |
| Filter to **Study records** and try to open one | No *View* at all: the row says *via export* |
| Set up a study with **Development study** ticked, run a session in it yourself, then find it under **Study records** | The kind reads *study · task (development)* and **View** is there; it opens under a reason, and the access log entry says *(development study)* |
| On that development study, try **Set seed**; on a study that has a seed, try to tick **Development study** | Both refused: a development study never carries a seed, and a seeded study is a registered one |
| Enroll someone in an ordinary practice study, then try to tick **Development study** on it | Refused: the choice is fixed once anyone is enrolled |
| Open one of **your own** dialectics from the list | No reason asked, and no entry in the log |
| View another account's practice dialectic under a reason, press **DELETE**, and submit with the reason box empty, then with the name mistyped | Refused both times; the dialectic is still there and the log shows only the view |
| Give a reason for the deletion and type the name exactly | The dialectic is gone from the list and from its owner's home page; the log has a *delete* entry with your reason, and it stays there |
| In a development study's record, look for **DELETE** | There is none: study records are never deleted |
| Open an invitation link and try to create the account **without** ticking *I have read what is recorded* | The button stays disabled; the server refuses it too |
| Sign in as a practice account that was created **before** this release | The notice appears once, with the research-use box unticked; it does not appear again |
| As the practice account, open **Privacy**, tick the research-use box, close, reopen | It is still ticked; untick it and it stays unticked |
| View that account's dialectic as an administrator under a reason, then sign in as the account | The list says *looked at by an administrator 1×*; **ACCESS** in the dialectic shows your name, the time and the kind of reason — not the sentence you typed |
| **Dialectics** → **RESEARCH USE** with nobody opted in | *0 accounts*; **EXPORT NOW** is disabled. Tick the choice on the practice account and come back: 1 account; the export builds, downloads, and the account's dialectic shows a *records* entry under *Owner agreed to analysis* |
| From one of your own dialectics, press **Records** in the top bar | An archive downloads: the position, the conversation, the turn log, the state events |
| **System** → *Consistency check* | Everything registered has a file, every file is registered, and no session is held by anyone but a dialectic's owner |
| **System** → **BACKUPS**, the morning after a day of sessions | A line for a *scheduled* backup made since those sessions; on the real site it says *encrypted* and *copied*, and nothing on the card is red |
| Make an export, download it, download its **names key**, open the Study tab's participant list a few times; then **System** → *Audit log* | One entry each for the export made, the download and the key, and **one** for the participant list however often you opened it — each with your name and the time; *Views of the key* shows the last two kinds only |
| As admin, on a practice participant's *interview* line: upload a picture or a recording instead of a text file; then a text file of a few words | Both refused with a sentence saying why — *not a plain-text file*, *too short* — and nothing is stored |
| Upload a proper text file with the box about the audio **unticked**; reload the page | The transcript is there with the date the audio is due by; nothing is red until that date has passed |
| Upload a second transcript for the same participant | Refused: remove the first one, then upload |
| **Remove** a transcript with the reason box empty, then with a sentence | Refused, then done: the line goes back to *no transcript* with a note of who removed it and why |
| Sign in as a **researcher** and open the Study tab | The participant list has no *interview* line at all |
| Sign out and in again; have a second person sign in | A *signed in* entry for each, saying how (a password, an emailed link) |
| **BACK UP NOW**, then read the card again | One more backup, marked *by hand*; the count kept on the server goes up by one |

## What you can't probe from the browser

These need the server, so they are the admin's or the study lead's, and
worth asking about rather than assuming:

- What happens to a participant mid-turn when the **service restarts**
  (an upgrade, a reboot).
- A **restore** from backup (`elenchus restore`): whether the drill has
  been done with the backup key taken from where it is kept, and how
  long it took.
- **Email** — on the practice site the mail provider is sandboxed, so
  invitations and reset links are not emailed to anyone but the account
  owner; the Invites tab tells you so each time. The real site will
  differ.
- The **server clock**, which stamps everything (the System tab shows
  it).

If something on this page turns out not to be true, that too is a
finding.
