# Study Runbook

For the person **running the study day to day**: setting it up, enrolling
participants, sending links, handling what goes wrong, assigning texts to
the panel, exporting. Click by click.

This is the runbook for the Sloan Foundation-funded study (grant
G-2026-79650).

For *why* the study is built this way — the design, counterbalancing,
what is captured, blinding — read [Running a Study](study.md). For
recruitment, scheduling and what to say to participants, follow the study
protocol; this runbook covers only the platform — including the consent
form, which participants complete here.

**You need:** the site address and an account — `researcher` or `admin`.
You get one from an **invitation link**: open it, choose a display name
and a password (the link works once), and from then on sign in at the
site's address with your email address (not the display name) and password.
If the browser is signed in to another account when you open the link, the
page says so and offers to sign out of it first.

| Your account | The button, top right | What you see |
|---|---|---|
| `researcher` | **STUDY** | two tabs: **Study** and **Judging** — everything in sections 1–10 |
| `admin` | **ADMIN** | seven tabs: the same two, plus **Invites**, **Users**, **Dialectics**, **Costs** and **System** — see [If you are the admin](#if-you-are-the-admin) |

**A researcher can:** set up a study, enroll participants, watch their
progress, close an abandoned session, assign texts to judges, export and
download the data.
**Only an admin can:** create accounts (including judges'), reset a
password, download the key that links codes to names, change the AI model
or its key, take a backup, see costs and alerts. If you are a researcher,
"ask the admin" below means exactly these.

Almost nothing needs access to the server itself; the few things that do
are listed [at the end](#what-still-needs-access-to-the-server).

---

## 1. Sign in

Go to the site, sign in. Press **STUDY** (or **ADMIN**) at the top right
and open the **Study** tab.

## 2. Set the study up — once

**Study** tab → the *Study* box → **Setup / edit topics** (it opens by
itself if nothing has been set up yet).

| Field | What to enter |
|---|---|
| Study id | A short name with no spaces, e.g. `PILOT`. It appears in export file names. Use a separate id — e.g. `TRAINING` — for practice. |
| Topic A / Topic B — title | What the participant will see as their topic. |
| Topic A / Topic B — brief | One or two sentences of framing, shown under the title. |
| Minimum hours between sessions | How long a participant's second link stays shut after their first session ends. `48` = two days. |
| Maximum days between a participant's two sessions | `21` unless the study lead says otherwise. **Not enforced** — the second link still opens — but a pair outside it is flagged in the list and in the export, for the analysis. `0` = no maximum. |
| Allocation seed | **For the real study only**, and **not by you** if you will run sessions: a team member who won't administer sessions enters any phrase here, once, before the first enrollment, writes it down, and deposits the two hashes the page then shows (of the seed, and of the list it fixes) with the registration. From then on each participant's order and topics are fixed by the list and **hidden from you until you press Schedule session 1**. Leave it empty for a practice study. |
| Length of the main task, in minutes | Leave **empty** for the real study (the usual 60). For a practice study, enter `5`. It is a **hard stop**: the clock shows it, reminders come ten minutes before and at the limit, and when it is reached the participant's text is submitted as it stands and their session moves on. Set it before the first participant starts and don't change it afterwards. |
| Development study | **Leave unticked for the real study.** Tick it for a study the team runs *on itself* to tune the system (for instance `DEV`): its sessions work exactly like a participant's, but their records can be opened in the **Dialectics** tab under a reason, logged. It can't carry an allocation seed, and the choice is fixed once anyone is enrolled — a real study can never be made into one later. |

Press **Save study**.

> **Get the topic wording right before you enroll anyone.** The wording is
> copied onto a participant's links at enrollment. If you edit a topic
> later, people already enrolled keep the *old* wording; only later
> enrollments get the new one.

### The consent form — the study lead, once

Below the *Study* box is **Consent form**. For the real study, before
anyone is enrolled: choose the consent form file — a JSON file with the
approved wording, which the study lead prepares (the
[Study Guide](study.md#consent) has the format) — and press **Upload the
consent form**. From then on the study will not schedule or open a
participant's first session until they have completed it.

If the approved wording changes, upload the new file the same way. People
who have already consented keep the version they agreed to; the study
lead decides whether any of them must be asked again.

**The judges have a consent form of their own.** It is uploaded with the
same button — its file says `"audience": "judge"` — and the card then
has a *JUDGES* line. There is nothing to send and nothing to collect:
each judge is shown the form **in their own queue, before their first
pair**, and their pairs open when it is in. *Panel progress* (Judging
tab) says who has completed it, and the To do list names any judge who
has not.

### The model and the probe set — the study lead, once

Below the *Study* box is **Model and probe set**. For the real study,
before anyone is enrolled:

1. **Designate the model.** Enter the model identifier the study is to
   run on (the page offers the one the application is set to) and press
   **Designate**. Then press **Check now**: the line should turn to
   **ACTIVE**. If it says the provider reported a *different* identifier,
   the name you entered is an alias: designate the identifier the
   provider reported, have an administrator set the application to it
   (Settings, the gear icon), and check again.
2. **Upload the probe set** — the JSON file of commitment sets the study
   lead has prepared (the [Study Guide](study.md#the-probe-set) has the
   format).
3. **Make the baseline**: press **Run the baseline**. It makes all the
   planned runs one after another — leave the page open or come back
   later; the *Baseline* line counts them. (If a run does not complete the
   series stops; press it again.)

A practice study needs none of this; the practice run below tries it once
with an example file.

## 3. Enroll a participant

**Study** tab → *Enroll participant*. Type the person's name (or whatever
label your tracking sheet uses). Under *From screening*, record what you
learned when you screened them — their hands-on ontology-engineering
experience, how much they use LLM tools, and whether they nominated a
topic; these go into the data beside their code, never their name. Then
press **Enroll**.

> Use the **ENROLL button** — and enroll each person **once**. Every press
> creates a new participant and uses up a place in the randomization.

The platform then:

- gives them the next code — `P01`, `P02`, …;
- **decides at random** which condition and which topic they get first
  (balanced, so you never choose — and shouldn't);
- makes **their link** — one personal link for the whole study.

They appear in the **Participants** list:

```
P03  Test Person Three   [COPY THEIR LINK]   elenchus first · topic A first
  session 1  elenchus  Occurrence and its relatives…   scheduled
  session 2  baseline  Taxon names and taxon concepts  scheduled   waiting: session 1 not started
```

The name you typed is **never exported** — it is only for you. The code is
what appears in the data. Keep your own record of who is which code.

**In a study with a consent form** (the real study), each person's row
also gets a *consent* line. The form is the first thing on **their
link** — which is why the link is the first thing you send them, with the
information letter, at least three days before their first session. They
tick the statements, type their name and submit, and the line turns to
*given* with what they chose. Before you schedule their first session:

1. Press **Read the form** if you want to see it: the platform has
   already made sure every required statement is ticked — the form can't
   be submitted otherwise — so this is to check the name is theirs.
2. The **researcher's statement** — that you informed them and answered
   their questions — is offered when you press **Schedule session 1**:
   the page shows its words and asks whether to make it under your name
   in the same step. (Or press **I make this statement** on the form at
   any time.)

**No consent, no session:** until the form is in, *Schedule session 1*
stays greyed out, and their page shows the form and no way to start a
session.

**In a study with an allocation seed** (the real study), enrolling does not
show the order or issue the links: the row says *sequence hidden until
session 1 is scheduled*. When you have agreed a date for the person's
first session, press **Schedule session 1** on their row — that is the
moment their sequence is revealed to you, and the moment *Start session
1* appears on their page. Not before: the registration promises the
administrator learns the sequence only then. **Their link is there from
the start** (it says nothing about the order), so they can complete the
consent form before you schedule anything.

**Replacing a drop-out.** Tick **Place by hand** and choose the same
"first condition" and "first topic" as the person being replaced, then
Enroll. Only do this for replacements.

**"balance across the four order × topic cells: 3 / 2 / 3 / 2"** next to
the study name is how many people are in each of the four combinations.
It should stay within one of even. You don't need to act on it.

## 4. Send their link — once

Press **Copy their link** beside the participant's name and paste it into
your message to them. **That is the only link they need, for the whole
study**, and you send it once. It opens a page of their own:

- the **consent form** (in a study that has one), and afterwards their
  copy of what they agreed to;
- **Session 1** and **Session 2**, each with a **Start** button when it
  is open — and, when it is not, the reason in a sentence: *not scheduled
  yet*, *opens once you have completed the consent form*, *opens after
  session 1*, or the day and time from which session 2 opens. A session
  under way shows **Continue** instead.

The page shows the number of each session and nothing else about it: not
the topic, not which form of interaction — they learn those when the
session starts, as the design requires.

- The link is **personal and works like a key**: anyone who has it can
  open that person's page. Send it to the participant only; never post it
  anywhere shared.
- It isn't tied to one device. If a participant closes the browser, loses
  connection, or wants to switch computer mid-session, **the same link
  takes them back**: *Continue session* returns them to where they were,
  with their text intact.
- When a session ends, the last screen has **Return to your study page**,
  so the second session is found in the same place as the first.
- Someone enrolled **before** participants had pages has *Make their
  link* in place of *Copy their link*: press it once. The session links
  they were already sent go on working.

### Before a participant's first session: the model and the probe run

The session protocol has two checks before a first session. Both are on
the Study tab, in a study that has a designated model and a probe set:

- **The designated model is active.** The line at the top of *Model and
  probe set* says **ACTIVE**.
- **The pre-block probe run was completed.** The participant's row says
  *block N · probe run ✓*.

**You don't have to do either yourself.** When you schedule a
participant's first session (or, in a study without a seed, enroll them),
the platform starts their block's probe run if the block has had none,
and asks the provider which model is answering if that has not been
checked since something changed. Both take a few minutes at most, and
both show in the **To do** list while they are under way. What is left
for you is to **look** before the session — and if the list says the
model is not active, or a block has no completed run, press **Run before
block** (or **Check now**) yourself, and postpone if it cannot be put
right.

**If either fails, postpone the session** and tell the study lead. A run
that finishes **flagged** still counts as the block's run: a flag means
the model's behaviour on the probe set has moved from the baseline, which
the study lead documents and reviews; it does not stop sessions.

## 5. What the participant goes through

Useful to know when they write to you. One session, roughly 90 minutes:

1. **Welcome** — what the session involves. They press *Begin tutorial*.
2. **Tutorial (~15 min)** — the real screen, on a practice topic ("kinds
   of pets"): the conversation with the AI on the left, **their text on
   the right**. They write a first draft, press *Begin dialogue*, and are
   then asked to change a sentence and press *Send my changes*, to see
   that the AI responds to an edit. Nothing here counts. They press *Start
   the main task*.
3. **Main task (~60 min)** — their topic and its brief appear above the
   writing box; once the conversation has begun the brief folds away, and
   *Show task* brings it back. They talk with the AI and write their
   introduction. The text **saves by itself** every few seconds.
   - **They can edit the text at any time.** The AI reads it as it stands
     each time they send something. If they have changed it since, a
     *Send my changes* button appears under the text: it sends the edit
     without their having to write a message.
   - A clock shows their time on the task. About ten minutes before the
     end a note says how long is left. **When the time is up the task
     ends by itself**: the text is submitted as it stands and the screen
     moves on.
   - If you pause the clock (section 7), their screen says *Session
     paused* until you resume it: nothing can be typed or sent, and no
     time passes on their clock.
   - They can press **Finish session** before the time is up. That
     submits the text. It asks them to confirm, because **they can't come
     back to the task afterwards**, and says so if the AI has not read
     their latest changes. Finishing anyway is fine.
4. **Questionnaires (~10–15 min)** — four short ones, in this order:
   NASA-TLX, the Epistemic Experience Questionnaire, Trust in Automated
   Systems, the System Usability Scale. After session 2, five quick
   questions follow that compare the two sessions.
5. **Thank you.**

In one of their two sessions the AI is an ordinary chat assistant. In the
other it works differently: it keeps track of what they've committed to
and points out *tensions*, places where two things they've said may not
both hold. They answer each one with *Yes, that follows* or *No, it
doesn't follow*, and can change their text because of it. **Don't tell
participants which is which, which is "the new one", or what the study
expects to find.**

## 6. Watching progress

**Start with the To do list.** Above the participants, the page lists
what is waiting and on whom: **NOW** and **YOURS** are for you, in that
order; **UNDER WAY** is something the platform is doing; **WAITING ON
THEM** is a participant who has not completed their consent form. When
the list is empty there is nothing you need to do.

The Participants list shows each session's status:

| Status | Meaning |
|---|---|
| `scheduled` | Link not opened yet |
| `briefing` / `tutorial` / `active` | In progress — the participant is on that screen (or left it open) |
| `post_session` / `surveyed` | Text submitted; doing questionnaires |
| `complete` | Finished. **text ✓** confirms their text is in. |
| `interrupted` | Closed by a researcher (section 7) |
| `voided` / `expired` | Link cancelled / ran out |

Next to a waiting second session you'll see why it's waiting:
*"session 1 not started"*, *"session 1 still open"*, or *"opens Thu 8 Oct,
16:30 CEST"* — shown in **your** time zone. (The participant, if they try
the link early, is told the same moment in *theirs*.)

A red *sessions more than 21 days apart* next to a participant means
their second session opened after the study's maximum gap; an amber
*window closed* means the gap has passed and session 2 hasn't started.
Neither stops anything — tell the study lead.

An item *"the AI answered turn 3 in prose only"* means that on that turn
the AI replied without its structured answer: the reply reads normally,
but no claims or tensions were recorded and the participant was shown no
tension to accept or contest. Nothing needs doing in the session — tell
the study lead, who keeps count of how often it happens.

While a session is on its main task, its row shows **the participant's
clock** — time on the task, the same figure they see — so you can give the
protocol's time signals from it. The list refreshes itself every few
seconds while any session is under way; otherwise, reload the page.

A session that has ended says **log ✓** once its session log has been
filled in (section 8), and *log not filled in* until then.

## 7. When something goes wrong

| What you hear or see | What's happening | What to do |
|---|---|---|
| "I can't start my session — the page says to complete the consent form first." | Working as designed: no session opens before the consent form is in. | The form is at the top of the same page. If they have lost the link, send it again (*Copy their link* on their row) — it is always the same link. |
| "I've lost my link" / "the link says it isn't valid." | They need the link again, or copied only part of it. | *Copy their link* on their row gives the same link as before — it never changes. |
| A participant wants to **change an answer** on the consent form — or the form itself has changed and the study lead says they must consent again. | Asking again. Their consent is set aside until they complete the form again; what they gave before stays on record. | Press **Ask again** on their consent line and say why. There is nothing new to send: **their link** now shows the form again — tell them to open it. **Their sessions won't open until the form is back** — so not on the day of a session unless that is the point. |
| A participant will not tick a required statement. | Then they cannot take part; the form can't be submitted without it. | Answer their questions if you can; otherwise tell the study lead. Don't schedule them. |
| A session's row says **MODEL DIFFERS** in red. | A call in that session was answered by a model other than the study's designated one. A deviation has been logged on the session and an alert raised. | If the main task has not started, end the session there (**Close as interrupted**). **Tell the study lead the same day**, whichever it is. |
| The *Model and probe set* line says **NOT ACTIVE** or **NOT VERIFIED**. | The application is set to another model, or the provider answers under another identifier, or it has not been asked since something changed. The line says which. | Don't run a session. An administrator sets the model in Settings (the gear icon); then press **Check now**. |
| A probe run says **incomplete**. | One or more commitment sets got no answer (the AI was unreachable or busy). It doesn't count as a block's run. | Run it again. If it keeps happening, tell the admin. |
| A probe run says **FLAGGED**. | The model's behaviour on the probe set has moved away from the baseline. | Tell the study lead, who documents and reviews it. Sessions go on. |
| "My page says session 2 isn't open yet." | Working as designed: it opens after the minimum gap, and their page says from when. | Nothing to send. If the protocol genuinely allows an earlier session, the study lead can shorten the gap in Setup — it takes effect immediately. |
| "It says my first session is still open" — but they say they finished. | They reached the questionnaires (or earlier) and stopped. | Ask them to open **link 1** again and complete it. |
| A participant gave up partway and won't be finishing. Their session sits at `tutorial` / `active` forever, and link 2 won't open. | An unfinished first session holds the second one shut. | In the list, press **Close as interrupted** on that session. Everything recorded so far is kept; the session can't be reopened. Link 2 then opens once the gap has passed. **Tell the study lead** — an interrupted session is a protocol deviation to log. |
| The participant asks for a break — or you offer one because they are frustrated or upset. | The protocol: pause the clock, resume when they are ready. | Press **Pause clock** on their session. Within a few seconds their screen says *Session paused*; nothing is timed and nothing can be typed or sent. When they are ready, press **Resume clock**. The length of the pause is recorded by itself. Don't ask why they want the break. |
| The connection dropped, the AI was unreachable, their laptop crashed — and it cost them part of the hour. | A technical failure or interruption. If it cost **less than half the task**, the protocol gives the time back. | Press **Give back time** on their session, choose the kind, enter the minutes lost and what happened, and press **Give back**. Their clock steps back by that much, and a deviation is logged with the length and cause in the same step. (A figure larger than the time on their clock is refused — it is a slip, not a loss.) If the failure is still going on, press **Pause clock** first — and do that at once if they are close to the end, because once the clock has run out and their page has moved on, the task can't be reopened. For a loss of half the task or more, **Close as interrupted** and tell the study lead; the session is not repeated on the same topic. |
| Something else went wrong **during** a session — they left early, they typed personal information into the application, they said they knew the topic in advance, anything the protocol didn't allow for. | A protocol deviation. The analysis needs to know, and it must be recorded before any text is judged. | Press **Log deviation** on that session, choose the kind, write what happened and when — and how many minutes it lasted, if it has a length — and press **Log**, at the time, not later. It can't be edited or deleted; log another if you need to correct one. Closing a session as interrupted logs one by itself, and so do the clock ending a task and time being given back. |
| "I closed the window / my laptop died." | Nothing is lost; the text autosaves. | They open the **same link** again. |
| "The AI isn't answering" / "Couldn't reach the AI service…" / "The AI service is busy. Please send your message again in about 20 seconds." / "The AI took too long to respond…" / "Something went wrong. Please try again." | A temporary problem reaching the AI. Their text is safe, and the failed message is logged. | Ask them to wait a minute — or as long as the message says — and send the message again. If it goes on, press **Pause clock** so they lose no more time, and contact the admin. When it works again, **Give back** the minutes they lost before you paused, then **Resume clock**. |
| "This study link has already been used." | The session behind that link is finished. | Expected once they're done. If they *weren't* done, contact the admin with the participant's code. |
| "I can't change my text any more." | The text is open for the whole session: they click in it and type. It is locked only while you have the clock paused, and once the time is up. | Ask them to click in the white box under *Your text*. If it really doesn't take typing, ask them to reload the page — nothing is lost — and tell the study lead what they saw. |
| "Does the AI know I changed my text?" | It reads the text as it stands each time they send something, not while they type. | They press **Send my changes** under the text, or just send their next message. |
| "I pressed Finish by mistake." | The text they had at that moment was submitted. **It can't be reopened.** | Tell the study lead, with the code and session number. Don't enroll them again. |
| A participant **stops** — during a session or between the two. | A withdrawal. Ask whether what has been collected may be kept. | On their row press **withdraw…**. If the data may be kept, choose the first option and **Record the withdrawal**: a session under way is closed, their link stops offering sessions, and nothing more is asked of them or of you. If they want it deleted, that is the next row. |
| A participant asks for their **data to be deleted** (at any time before publication; they write to the responsible researcher). | An erasure — an administrator's act, and the one thing here that cannot be undone. | An admin: **withdraw…** on their row → *They asked for their data to be deleted* → set the day they asked → type their code → **Erase their data**. Everything their sessions produced is removed, with their name; their code, their place in the randomization, their consent form, the panel's ratings of their texts and the log entry stay. Then read the *Withdrawals* box: it names anyone who downloaded an export earlier — **ask them to delete that copy** — and says when the backups will have let go of the data. It must all be done within 30 days of their asking. |
| The To do list says an **erasure did not finish**. | It was interrupted part-way; nothing is lost, but some of their data is still there. | An admin presses **finish the erasure…** on their row and confirms again. |
| A **judge** withdraws. | The same two choices, for their ratings. | **Judging** tab → *Panel progress* → **withdraw…** beside their name: OK keeps what they rated and closes their queue; to erase their ratings (an admin), cancel and type their name. |
| Something departed from the plan that is **not about one session** — a link sent to the wrong address, a session held outside its window — or **someone asks to see or correct their data**. | It belongs in the study's protocol log. | **Study** tab → *Protocol log* → *show, or add an entry*: choose the kind, the participant's code if one is concerned, the day, and say what happened in a sentence — the code, never a name. (A deviation *in* a session is still logged on that session's row; both appear in the one list.) Tell the study lead about a data request the same day. |
| You enrolled the wrong person / a duplicate. | A participant row can't be deleted. | Leave their links unsent. Tell the study lead so the code can be excluded — and so the randomization record stays honest. |
| A typo in a topic, found after enrolling people. | Enrolled participants keep the old wording. | Tell the study lead before changing anything. |
| The list shows nothing / "Researcher privilege required". | You're signed out, or signed in with a non-researcher account. | Sign in again. |
| **You** (or a judge) forgot a password. | If the site can't send email, "forgot password?" says so rather than pretending. | An admin presses **reset password** next to the person in the **Users** tab and sends them the one-time link it shows. With two admins, each can do this for the other. |

If in doubt: **write down the participant's code, the session number, the
time, and what they told you**, and pass it on. Never ask a participant to
send you their link "to check it" over a shared channel.

## 8. Before you leave the call: the session log

The session protocol ends with a log of the session. Most of it the
application has already recorded; you add the two things only you know.

1. On the session's row, press **Session log**.
2. Read what the application recorded: when the session opened, the
   sequence, condition and topic, **the model** (what the application is
   set to, and what the provider reported for this session's calls),
   pauses with their lengths, time given back, deviations, the minute the
   text was submitted, and whether the questionnaires are done. If
   anything there is wrong or missing, log a deviation saying so.
3. Answer **Consent confirmed aloud at the start of this session** — yes
   or no. (The protocol says a session proceeds only on a clear yes. If
   the answer is no, say so here and log a deviation as well.)
4. Write down **anything the participant said about foreknowledge,
   distress, or the procedure** — or leave it empty if they said nothing
   of the kind. **Write about them by their code, never by name**: this
   goes into the study's data.
5. Press **Save the log**. Your name and the time are stored with it.

Made a slip? Open the log again, change it and press **Save a
correction**. Every version is kept; the newest is the one that counts.

The provider reporting **two different models** for one session shows in
red: tell the study lead the same day.

## 9. Getting the texts rated

The panel rates **pairs**: a participant's two texts, one per session.
A pair can be handed out once **both** of a participant's texts are in.

**The coverage checklist is a step of its own, after the ratings.** If
the study has one (the study lead prepares the file), upload it on the
**Judging** tab — *upload the checklist* — whenever it is ready. **The
judges are not shown it while they rate**: their ratings must be their
own judgement, not a count of points. When every pair has been assigned
and every judge has finished — the To do list tells you — press **open
the checklist pass…**. Do it **once, and only when no more pairs will be
assigned**: from then on each judge is shown the checklist for each of
their texts, their ratings and rankings can no longer be changed, and
nothing more can be assigned in the study. It cannot be undone.

In the real study this means: **assign pairs once, after the sessions are
over**, rather than topping judges up along the way.

**Judging** tab → choose the study → choose a judge → **Assign all
complete pairs**.

- Do this **once per judge**. Every judge should get every pair, unless
  the study lead says otherwise.
- **Press it again later** to hand over pairs that completed since — it
  only adds new ones, and tells you how many. The tab says how many pairs
  are ready.
- *Panel progress* shows how far each judge has got: pairs done
  (`12 / 40`) and, once their queue is finished, how many of their
  condition guesses are in; *Submitted texts* shows how many judges have
  rated each text.
- In a study with a **consent form for judges**, *Panel progress* has a
  *consent* column. *not given yet* means the judge has not completed the
  form — they are shown it when they sign in, and **none of their pairs
  open until they have**; you don't send anything. *read* shows the form
  as they completed it. *ask again* (with a reason) sets their consent
  aside and shuts their pairs until they complete the form again — for a
  judge who wants to change an answer, or when the study lead says a new
  version must be agreed to.

Each judge sees each pair in their own random order, with their own
labelling of which text is *A* — so no ordering or labelling is shared
across the panel. They rate each text on four dimensions with a sentence
on each, rank the pair, and — only when every pair in their queue is
done — guess how each writer worked. That guess is asked last on purpose.

If the judge list is empty, nobody has created the judges' accounts yet —
an admin does that ([below](#creating-a-judges-account)). Send each judge
the [Guide for Judges](judge-guide.md) with their invitation. You don't
see the texts or the ratings here, and judges never see who wrote a text
or how — keep it that way: don't discuss individual participants or
sessions with a judge.

## 9a. After session 2: the participant's own review — nothing for you to do

A participant who agreed on the consent form to open publication gets 14
days to look over their own texts and transcripts before anything is
released. **It starts by itself** when their second session ends: the
last screen tells them, and it is on their page — the same link — where
they can withhold an item or strike out passages themselves.

Their row gains a *release* line: *in their review until 25 Dec*, then
*review over — may be released*, with how many items and passages they
took out (you never see which). There is nothing to send and nothing to
collect. If someone writes to ask where their material is, it is on
their link. If a row says *their review has not opened* (someone who
finished before this existed), press **Open their review** and tell them.

**The open release** — the file that would be deposited — is built by an
admin from *Open release* on the Study tab, when the study lead says so.
The card says how many participants' material is ready and how many are
still in their 14 days; built before everyone is through, it is marked
partial. It is a different thing from the export below, which is the
team's own working data and is never published.

## 10. Exporting

**Study** tab → *Studies* → **Export** next to the study id. You can
export at any time — it's a snapshot, and doesn't change anything. Then
press **downloads** beside it: every export made for that study is listed,
newest first.

Each export makes **two files**:

- `study-PILOT-….tar.gz` — **the data. No names in it**: participants
  appear by code. Click the file name to download it. It is an ordinary
  compressed folder of JSON files (your computer can open it); the
  [study guide](study.md) says what each file holds.
- **names key (keep separate)** — the key that links codes to the names
  you typed when enrolling. **Only an admin sees this link.** It must
  never travel with the archive, sit on a shared drive, or be uploaded to
  any repository. Most days you don't need it at all.

Exports also stay on the server, so you can download one again later.

## 11. Ground rules

- Enroll each person once. Never choose anyone's condition or topic except
  to replace a drop-out.
- Links are keys. One person, private channel.
- Don't tell participants which condition is which, or what we hope to
  see. Don't help with the *content* of their text.
- Don't discuss participants with judges.
- A participant's dialogue is theirs. Nobody on the team opens it in the
  application, during a session or after; what a session produced reaches
  you through the export. The only sessions the team reads in the
  application are its own, in a study marked *Development study*.
  ([Who Can See What](data-access.md).)
- Log anything unusual — code, session, time — and tell the study lead.
- Practise on a separate study id. Never put test people in the real one.

---

## Practice run

Do this once, start to finish, before the first real participant. It
takes about half an hour, and nothing in it needs anyone else's help.

1. Sign in → **STUDY** (or **ADMIN**) → **Study** tab. Set up a study
   called `TRAINING` with two topics, a gap of `0` hours and a task length
   of `5` minutes.
2. Enroll "Practice Person". Note their code, which condition is first,
   and that session 2 says *waiting: session 1 not started*.
3. Press **Copy their link** and open it in a **private / incognito
   window**. This is the participant's own page — the one thing you send
   them. Session 1 has a **Start** button; session 2 says *Opens after
   session 1*. Notice what it does not say: no topic, no condition.
4. Press **Start session 1**. Go through the
   welcome. In the tutorial the conversation is locked until you have
   written a first draft: write a couple of sentences in the practice
   text box and press **Begin dialogue** — the AI's first reply is about
   what you wrote. Send one message. Then do what the box above the text
   asks: change or add a sentence and press **Send my changes** — the AI
   responds to the change, and the box goes away.
5. Start the main task. Write a first draft of two or three sentences,
   watch the word and sentence counts under the editor, and press
   **Begin dialogue** once it allows (fifty words or three sentences).
   **Reload the page** — the text and the conversation are still there
   and the clock kept going.
6. Close the window entirely. Open their link again and press **Continue
   session 1** — you're back in the task.
7. Wait for the time reminder — with a five-minute task it comes at one
   minute — and then for the clock to run out: at five minutes the editor
   locks, the text is submitted as it stands, and the screen says *Time is
   up*. (Reopen the link afterwards: you are past the task, not back in it.)
8. Press **Continue to questionnaires** and do the four of them. The
   session ends on *All done*. Press **Return to your study page**:
   session 1 says *Completed ✓* and session 2 now has its **Start**
   button.
9. Back in your researcher window, reload: session 1 is `complete`,
   **text ✓** with a *timed out* mark, and session 2 no longer says it's
   waiting.
10. Start session 2 from their page and do it the same way as far as the
    main task, and notice the AI behaves differently. **Before you end it, practise the clock** from
    your researcher window, where the session's row now shows the
    participant's clock. Press **Pause clock**: within a few seconds the
    private window says *Session paused* and nothing can be typed. Press
    **Resume clock**. Then, once a minute or more has passed on their
    clock, press **Give back time**: try `3` minutes with a few words on
    what happened — it is refused, because that is more than half of a
    five-minute task — and then `1`, and watch the participant's clock
    step back a minute and a deviation appear on the row. (Time lost
    can't be more than has passed on the clock, so `1` is refused too if
    you are quicker than that.) Now end the task yourself: press **Finish session** with a very
    short text, read the warning about its length, and confirm. Then the
    questionnaires again: this time there are five, the last one comparing
    the two sessions, and *All done* shows the answers you gave to it.
    Last, press **Session log** on session 2, read
    what the application recorded — your pause and the minute given back
    are there — answer the consent question, and save it.
11. Enroll "Drop Out", open their link, start session 1 and stop at the
    tutorial. Back in the list, press **Close as interrupted**.
12. A practice judge. If you are an admin, [create one](#creating-a-judges-account)
    and open its invitation link in a private window to sign up — under
    an email address that isn't already an account's: one address can't
    hold two accounts, so if yours is `you@example.org`, sign the judge
    up as `you+judge@example.org`. If you are a researcher, ask an admin
    for one. Then **Judging** → assign all
    complete pairs to them (your practice person's two texts are one
    pair); as the judge, in the private window, open the pair, rate both
    texts with a sentence on each dimension, choose the better one and
    submit; reopen it and revise; then do the *one last step* — the guess
    at how each writer worked. Check *Panel progress* from your own
    window. Read the [Guide for Judges](judge-guide.md) as you go — it is
    what you will send the real panel.
13. **Export** `TRAINING`, press **downloads**, and download the archive.
    Open it: find your practice person's text and the judge's rating. If
    you are an admin, download the **names key** once too, to see what it
    is — then delete your copy.
14. If you are an admin: open **System** and press **Back up now**; open
    **Costs** and find what your practice run cost under *Studies*.
15. If you are an admin: practise [the interview transcript](#the-interview-transcript).
    Save a page of any text of your own as a plain-text file. In the
    **Study** tab, on Practice Person's *interview* line, press **Upload
    transcript**, choose the file and leave the box about the audio
    **unticked**. The line now says when the audio must be gone by. Press
    **Confirm audio deleted**, tick the statement and confirm. Then
    **Download** the transcript, and **Remove** it with a sentence saying
    it was a practice file. Open **System** → *Audit log*: the upload, the
    download and the removal are each there, under the participant's code.

16. Practise **the model and the probe set**. In the **Study** tab, under
    *Model and probe set*: press the button that offers the application's
    current model, then **Designate**, then **Check now** — the line turns
    to **ACTIVE**. Download the [example probe set](probe-set-example.json)
    (four commitment sets about tides and clouds), choose it and press
    **Upload the probe set**. Your practice people's rows now say
    *block 1 · no probe run yet*. Press **Run before block** with `1`
    beside it, and wait a minute: the run appears in the table with its
    two rates, the rows turn to *probe run ✓*, and **Items** shows what
    the AI proposed for each commitment set. (It says *not judged*: a
    run is compared with the baseline only once the baseline has its
    runs — try **Run a baseline run** three times if you want to see
    that.) Each run costs a few cents; find it in **Costs** under
    *Probe-set runs*.

17. Practise **consent**. Download the [practice consent form](consent-form-example.json),
    and in the **Study** tab, under *Consent form*, choose it and press
    **Upload the consent form**. Your practice people now have a *consent*
    line saying *not given yet*: that is how someone enrolled before the
    form existed looks — the form is now on their page. Enroll "Consent
    Person", press **Copy their link** and open it in a private window:
    the consent form is at the top, and both sessions say *Opens once you
    have completed the consent form above*. Tick the three required
    statements and the choice about open publication (you will need it
    in step 21), type a name, and press **Give my consent**. The page now says *Completed ✓* — **show your copy** is
    what they can print — and session 1 has its **Start** button. Back
    in your window the line says *given*, with the choices, and the **To
    do** list has the researcher's statement under *YOURS*. Press **Read
    the form**, check it, and press **I make this statement**. In the
    private window, press **Start session 1**: it works. (From here on
    `TRAINING` asks for consent: every new practice person needs their
    form in before a session opens.)

18. Practise **the judges' consent form**. Download the
    [practice form for judges](judge-consent-form-example.json) and upload
    it with the same button under *Consent form* — the card gains a
    *JUDGES* line, and *Panel progress* (Judging tab) says *not given
    yet* for your practice judge. As the judge, in the private window,
    reload: the queue is replaced by the consent form. Tick the three
    required statements, type a name and press **Give my consent** — the
    pair is back, and *your consent form* at the foot of the queue shows
    the copy. In your own window the *consent* column now has a ✓;
    press *read*.

19. Practise **a withdrawal**. Enroll "Leaver", copy their link, and in
    the private window complete the consent form on it, start session 1
    and go as far as the tutorial. In your own window press
    **withdraw…** on their row, leave the first option chosen and press
    **Record the withdrawal**: the row says *WITHDREW — data kept*, the
    session is `interrupted`, and their page (reload it) says they have
    withdrawn. If you are an admin, press **erase their data…**, type
    their code and press **Erase their data**: the name on the row is
    gone, the *Withdrawals* box lists what was removed, and the archive
    you made in step 13 is no longer under **downloads** — it held their
    data. (Yours from step 13 is the copy it tells you to delete.)

20. Practise **the coverage checklist**. Download the
    [practice checklist](coverage-checklist-example.json) and, on the
    **Judging** tab, choose it and press *upload the checklist*. Nothing
    changes for your practice judge: reload their queue and it says the
    remaining steps open once the study team has closed the queue. In
    your own window the To do list (Study tab) says to open the checklist
    pass. Press **open the checklist pass…** and read the warning — in a
    real study this is done once, when no more pairs will be assigned.
    As the judge, reload: *a short checklist for each text* is at the top
    of the queue. Open it, answer every point for both texts and save
    each. Then try to reopen the pair and change a rating: it is locked.
    *Panel progress* shows `checklists 2 / 2`.

21. Practise **the participant's review and the open release**. Your
    "Consent Person" ticked the open-publication choice in step 17 and
    started session 1. Finish both of their sessions from their link
    (short texts will do). Session 2's last screen now says their
    material is on their study page: press **Return to your study page**
    → **Look over your material**. Strike out a sentence by clicking it,
    tick *withhold this item entirely* on one of the transcripts (the
    structured session also shows the record of claims and the order of
    your moves; striking a claim from the record strikes it from the
    moves too), and
    press **Save my choices**. In your own window their row has a
    *release* line: *in their review until …*, *1 item withheld · 1
    passages removed*. If you are an admin, look at the **Open release**
    card: *0 ready · 1 still in review*. In the private window press **I
    have finished — release as shown**; the card now says *1 ready*.
    Press **Build the open release**, download the file and open it: the
    sentence is replaced by *[removed at the participant's request]*, the
    withheld transcript is not there, and nobody's name is anywhere.

22. Practise **the protocol log**. In the **Study** tab open *Protocol
    log*: the deviations you logged on sessions and Leaver's withdrawal
    are already in it. Add an entry of kind *data request* for one of
    your practice people, with a sentence saying they asked for a copy of
    their data. It joins the list, and cannot be changed afterwards.

Leave `TRAINING` in place — you can practise in it again, and it never
mixes with the real study's data.

When the practice run has gone through cleanly, the next thing to do is
the opposite: [Trying to Break It](robustness-probes.md).

---

## If you are the admin

Everything above works the same for you. These are the extra things only
you can do. For more detail on any of them, see
[Administration](administration.md).

### Creating a judge's account

**Invites** tab → choose the role **judge** → enter the judge's email — it
is what they will sign in with (leave it empty and they are asked for it
when they sign up) → **Issue**. The page shows **a
link**, and says what happened to the email: *also emailed*, *nothing was
emailed*, or — in red — **the email could not be sent**. Unless it says
*also emailed*, **copy the link and send it yourself**, with the
[Guide for Judges](judge-guide.md). Even when it was emailed, keep the
link until the person confirms they're in: a mail server accepting a
message is not the same as it arriving, and university mail often puts a
first message from a new sender in the junk folder. The link works once and lasts 30
days.

The same goes for a second researcher or another admin: choose that role
instead. Accounts can't be created any other way.

> **Never change a judge's role once texts are assigned to them**, and
> don't give a judge a second, more powerful account. A judge who can see
> the Study tab sees which condition produced each text. The platform
> refuses the role change; don't work around it.

### People and passwords

**Users** tab. Next to each person: **reset password** (gives you a
one-time link to send them — it also signs them out), **deactivate**
(they can no longer sign in; everything they did is kept), and the *kind*
menu to change someone's role. You can't change your own role or remove
the last admin — that is what a **second admin** is for. Have one.

### The names key

In **downloads** (section 10) you — and only you — see a second link,
*names key (keep separate)*. It asks before downloading, and the download
is entered in the **audit log** (System tab) with your name and the time.
Keep it somewhere the data archive is not.

### The interview transcript

Each participant is interviewed once, straight after the questionnaires
of their second session. **The recording never goes on the server** —
only the transcript does, and you put it there.

The participant's last page shows their five answers comparing the two
sessions. Ask them to keep it open and read the answers out: the interview
starts from them. If the page has been closed, ask the interview's
questions without them.


1. Record the interview **on your own device** (the call's local
   recording — not its cloud recording, transcription or AI features).
2. Transcribe it **on that same device**, and check the transcript
   against the audio.
3. Save the transcript as a **plain-text file** (`.txt`).
4. **Study** tab → the participant's *interview* line → **Upload
   transcript**. Give the date of the interview and choose the file.
5. **Delete the audio and every local copy** — the recording and your
   copy of the transcript, in the trash and in any synced or backed-up
   folder too — **within 72 hours of the interview**. Then confirm it:
   tick the statement when you upload, or, if you had not deleted them
   yet, press **Confirm audio deleted** afterwards. The confirmation is
   recorded with your name and the time. Until it is given, the line
   shows the date the audio is due by, and turns red after it.

There is one transcript per participant. If you uploaded the wrong file,
or the participant asks for a passage to be taken out, **Remove** the
transcript (it asks why, and keeps a note) and upload the right one.
**Download** gives you a transcript back, named by the participant's
code; treat your copy as you would the names key, and delete it when you
have finished. Transcripts are **not in the export**: they can identify
the person, and only an admin can reach them. Every upload, download and
removal is in the audit log.

### The audit log

**System** tab → *Audit log*. Every sign-in, every export made or
downloaded, every download of a names key, every opening of a study's
participant list and every upload is entered there: who and when. Nobody
can change it. If a data steward or an ethics board asks who has taken
data out of the system, this is the answer — *Download JSON* gives them
the whole of it.

### Before and after each day of sessions

**System** tab:

- **Status** should be all green: *API key set*, enough disk. If it says
  **NO API KEY**, participants can't get replies — set the key with the
  gear icon on the home page before anyone starts.
- **Email** says whether the last message the site sent was accepted. If
  it says **the last message FAILED**, it gives the reason in plain words
  — most often that the mail provider only delivers to verified addresses
  (an Amazon SES "sandbox") — and until that is fixed on the server, send
  every link by hand.
- **Alerts** lists what the platform has complained about: an AI outage,
  a rejected key, an email that could not be sent, a day's spend far above
  normal. If a participant
  reports the AI not answering, look here first; note the time.
- **Backups** — the server backs itself up once a day, and by itself a
  few minutes after each session ends; you don't have to press anything.
  The card says when the next daily one is, whether backups are encrypted,
  and whether they are copied off the server; a red line there is for
  whoever maintains the server. **Back up now** makes an extra one. The
  *export* is what you download to keep the data.

**Don't change the AI model while a study is running** (gear icon → model).
Every turn records the model it used, so a change would show — but it
would still muddy the comparison.

### Costs

**Costs** tab: what the AI has cost — by day, by model, and per study
session under *Studies* — against the budget you enter, with a ledger for
hosting bills underneath. It raises an alert if a single day's spend
passes a threshold you can set there. See
[Cost and usage](administration.md#cost-and-usage).

### What still needs access to the server

Not much, and none of it is part of running a session:

- **upgrading** to a new release, and **restoring** from a backup;
- **setting up where backups go** — the backup key, and the place they
  are copied to off the server (a backup on the server doesn't survive
  losing the server; the System tab says whether there is a copy);
- **setting up email** (until then: copy links by hand, as above) and
  having alerts emailed;
- **fixing the server's clock** to UTC if the System tab says it isn't.

If the site is down altogether, or System shows a problem you can't
clear, that is for whoever maintains the server — send them what the
System tab says and the time.
