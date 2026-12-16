# Administration

This guide is for the **platform administrator** — the person who runs an
Elenchus server, creates accounts, and keeps it healthy. For deploying the
server in the first place, see [Deployment](deployment.md) and the
[Operations Runbook](OPERATIONS.md); for running the human-subjects study,
see [Running a Study](study.md).

## Roles

Every account (an *actor*) has a `kind` that determines what it can do.
Routes are gated by role, and a higher role inherits the powers of the
lower study roles it supervises.

| Kind | Can do | Gating |
|---|---|---|
| `admin` | Everything: issue invites, manage users and their roles, set the LLM provider and key, see costs, back up, audit, plus all researcher powers | `require_admin` |
| `researcher` | Run studies: set a study up, enroll participants, assign texts to judges, export study data | `require_researcher` (admin or researcher) |
| `user` | Create and work in their own dialectics | authenticated |
| `judge` | See the blinded texts assigned to them and rate each one | `require_judge` (admin or judge) |
| `participant` | Passwordless study participant; the study token is the only credential | token only |
| `opponent_llm`, `system` | Internal actors used for attribution | — |

Non-owners get **404** (not 403) when addressing another actor's session or
base, so the API never leaks that a name exists.

## Bootstrap the first admin

One-time, before the first launch (the server holds `platform.duckdb`
open, so the admin must be created while the server is stopped):

```bash
elenchus admin create --email admin@local --name "Study Admin"
```

It prompts for a password, or reads `ELENCHUS_ADMIN_PASSWORD` for a
non-interactive create. The command is idempotent — re-running for an
existing email offers to reset the password.

Migrating a pre-0.2 single-user install? Run `elenchus migrate-legacy
--create-admin` once to relocate flat-layout dialectics into
`bases/{actor_id}/…` and register them under the admin.

## The admin dashboard

Admins see an **ADMIN** button in the home header. It opens a dashboard
with seven tabs:

- **Invites** — issue an invite (choose the kind of account — there is
  no default, so a judge can't be issued a `user` invite by oversight —
  optionally pin it to an email), list outstanding/consumed/expired
  invites, and revoke unused ones. The account takes the invite's kind
  when it is created.
- **Users** — list every actor with id, kind, email, display name, and
  active/deactivated status (admins marked ★).
- **Study** — set a study up (its two topics), enroll participants (one
  step issues both of a person's session links, with a balanced random
  allocation), watch the roster, close an abandoned session, and export.
  (See [Running a Study](study.md) and the [Study Runbook](study-runbook.md).)
- **Judging** — assign submitted texts to judges and watch the panel's
  progress.
- **Dialectics** — every dialectic on the platform as a list you can
  search, filter and sort by name, owner, kind, activity and cost; and,
  with a reason, a read-only view of one. (See
  [What an admin can and cannot see](#what-an-admin-can-and-cannot-see).)
- **Costs** — what the LLM calls have cost (by model, by purpose and per
  study session), a ledger of hosting / domain / email charges, and both
  against their budget lines. (See [Cost and usage](#cost-and-usage).)
- **System** — is it healthy: release, AI key, email, disk, clock; the
  alerts it has raised; backups (and *Back up now*); a consistency check.
  (See [The System tab](#the-system-tab).)

The Study and Judging tabs drive researcher-gated routes. A `researcher`
account sees a **STUDY** button instead of ADMIN, opening the same
dashboard with just those two tabs; an admin sees all seven, so a sole
admin can run a pilot end to end **without a shell on the server** — the
[Study Runbook](study-runbook.md#if-you-are-the-admin) has the admin's
click-by-click, and lists the few things that still need server access. **Judge accounts are created by an
admin** (invite with role `judge`) — researchers can assign work to judges
but not create them.

### What an admin can and cannot see

An admin runs the platform; that does not include reading what people
write in it as a matter of course. **Only its owner can open, change or
delete a dialectic** — your home page lists your own dialectics and
nobody else's, and asking for someone else's on the ordinary routes gets
the same *not found* anyone would get.

The **Dialectics** tab is the deliberate exception.

- **The list** is metadata: each dialectic's name, owner, kind, last
  activity, number of turns and cost, and how often it has been looked
  at. Search it by name or owner, filter by kind, sort by activity, cost,
  turns, owner or name. The search does not look inside dialectics.
- **View** asks why before it shows anything: pick what it is for and
  write a sentence. You then see the conversation and the position,
  **read-only** — there is no input box and nothing to accept, contest or
  retract. One reason covers that dialectic for thirty minutes.
- **PDF** and **Records**, in the viewer, download the report and the
  raw records (state, transcript, turn log, state events, a database
  dump) under the same reason. Records are what you want for offline
  analysis — and for analysis of someone else's dialectic the reason to
  give is *Owner agreed to analysis*, after asking them.
- **Access log** lists every view, PDF and records download of a
  dialectic by someone other than its owner: who, when, which, whose and
  why. It can be downloaded, cannot be edited, and the latest entries
  also show in the System tab. Your own dialectics need no reason and
  leave no entry.
- **Delete**, in the viewer, removes an ordinary dialectic for good. It
  asks for a reason of its own — the owner asked for it; their account is
  being closed; an abuse or policy concern; other — and for the
  dialectic's name typed back; the reason you gave to look at it does
  not carry over. The deletion goes into the access log beside the views,
  and the entry stays after the dialectic is gone. There is no bin: a
  mistaken deletion is a restore from backup, by whoever has the server.
  Your own dialectics delete with the name typed and no reason.
- **Study records** appear in the list, by participant code, and cannot
  be opened here or deleted by anyone. What a session produced reaches
  you through the study export.
- **Research use** (a pane of the tab) shows how many account holders
  have turned their research-use choice on and how many ordinary
  dialectics that covers, and builds the **research export**: those
  dialectics' records with owners as `U-001`, `U-002`, …, the key in a
  separate admin-only file. Each dialectic taken goes into the access
  log as a records download under *Owner agreed to analysis*, where its
  owner sees it. Nobody who has not turned the choice on is ever in it;
  a choice turned off is honoured from the next export.
- **What owners see.** Each owner's list marks a dialectic an
  administrator has looked at, and its **Access** button lists every
  occasion: when, which action, which administrator, and the *kind* of
  reason — never the sentence, which stays in the log here. Write the
  sentence accordingly.
- **The notice.** Every account holder accepts a versioned notice of
  the policy at sign-up, or on first sign-in for accounts that predate
  it (`notice.py`; the version is recorded with the account). Rewording
  it bumps the version and shows it to everyone again.
- **A development study's records** are the exception. When the team
  wants to read whole sessions to tune the system — the opponent's
  prompt, above all — it sets up a study with *Development study* ticked
  (Study tab, setup) and runs the sessions itself: the same practice,
  task, clock and writing pane a participant gets. Those records are
  listed as *study · task (development)* and can be opened like any
  other dialectic, under a reason, with the access log saying what they
  are. A development study cannot carry an allocation seed, and the mark
  is fixed once anyone is enrolled — so a real study can never be turned
  into one afterwards. The System tab's *Prompts* row shows which prompt
  versions the instance is running, and whether a development instance's
  prompt directory is in force; see
  [The Opponent's Prompts](prompts.md).

The whole policy, written for the people whose work it concerns, is
[Who Can See What](data-access.md).

## Accounts and invites

Signup is **invite-only** by default (`platform_settings.signup_mode =
invite_only`).

1. An admin issues an invite (Invites tab, or `POST /api/admin/invites`)
   choosing the new account's role. If an email is given and an SMTP
   backend is configured, the invite link is emailed; otherwise the token
   is returned for you to share.
2. The recipient opens `/#token=<token>`, sets a display name and
   password — and their email, if the invite was issued without one (the
   page asks the server what the invite needs) — and the
   invite is consumed atomically (`POST /api/auth/signup`). Invites are single-use and expire after 30 days.

**The code in a link is a credential, so it stands behind a `#`**, in
every link the platform makes: an invitation, a password reset, a login
link, a participant's page, a session. A browser does not send that part,
and the page passes the code on in a request header, so it reaches no
request log: not this application's, and not that of the web server in
front or wherever that is copied to. Links made before December 2026
(`/?token=…`) still work.

Passwords are bcrypt-hashed (`BCRYPT_ROUNDS`, default 12 — never lower it
in production). Sessions are cookie tokens with a 30-day TTL; changing a
password or deactivating an actor revokes all of that actor's sessions.
**Magic links** (passwordless email login, 20-minute TTL) are available
via `POST /api/auth/magic-link`.

> Changing `signup_mode` away from `invite_only` is a direct
> `platform_settings` edit — there is intentionally no UI or API to open
> public signup.

## Managing users

The **Users** tab lists every actor with a per-row action.

**Deactivate / reactivate.** Deactivation is a **soft delete**
(`actors.deactivated_at`): the account can no longer log in and its
sessions stop working immediately, but its past contributions stay
attributed. The server refuses to deactivate your own account or the last
active admin. Reactivate restores access (it does **not** restore old
session cookies — they log in fresh); the **"+ new password"** variant
also forces them to set a new password at that next login (use it when the
deactivation was security-related). There is no hard delete.

- `PUT /api/admin/users/{id}/deactivate`
- `PUT /api/admin/users/{id}/reactivate[?require_password_change=true]`

**Change a role.** The *kind* column is a menu for every active person
other than yourself: pick `admin`, `researcher`, `user` or `judge`. This is
how an existing account is promoted — an invite can only create a new one.
The account keeps its id, so the studies it set up, the participants it
enrolled and the dialectics it owns stay with it, and the change applies
from the person's next request (no need to log in again). The server
refuses:

- your own role — another admin changes it, so nobody locks themselves
  out by accident;
- demoting the last active admin;
- the platform's own identities (`participant`, `opponent_llm`, `system`);
- **any change to or from `judge` once judging work has been assigned** to
  the account. A judge promoted to researcher or admin would see the
  condition and participant behind the texts they are rating.

Keep at least two admins: it is what lets one reset the other's password
or change the other's role. Bear in mind that an admin can change the LLM
model in Settings — during a study, agree that nobody does (every turn's
model is in the capture log, so a change would show, but it would still
confound the comparison).

- `PUT /api/admin/users/{id}/role` — body `{"role": "admin"}`

## Passwords & resets

Passwords are bcrypt-hashed; new passwords (set via reset or a forced
change) must be **≥10 characters**.

- **Admin reset** — the Users tab **"reset password"** button (or
  `POST /api/admin/users/{id}/reset-password`) logs the user out
  immediately and produces a **one-time link** (valid 24 h) that lets them
  choose a new password. The link is **emailed** when SMTP is configured,
  and **always returned in the UI** so you can share it directly when it
  isn't. Reset tokens are stored only as SHA-256 **hashes**, so a leaked DB
  or backup exposes no usable links.
- **Self-service** — the login screen's **"Forgot password?"** sends a
  reset link (60-minute TTL). The request is rate-limited and always
  responds the same way whether or not the email is registered (no
  account enumeration). This path only delivers once SMTP is configured.
- **Forced change** — `actors.must_change_password` makes a user set a new
  password on their next login before they can do anything else. It's set
  by "reactivate + new password" above; a successful change (or any reset)
  revokes the actor's other sessions.

> Self-service "Forgot password?" needs a working mail transport
> ([Deployment](deployment.md) → SMTP); admin resets work without one via
> the returned link.

## Cost and usage

Every LLM call the server makes is recorded in the `usage` table: who
made it, on which dialectic, the model, the token counts, latency, the
number of requests it took (one, unless the provider was busy or
unreachable and it was tried again — four at most), whether it succeeded,
and what it was **for** (an Elenchus turn,
a baseline chat turn, a PDF-report summary, a simulation persona — and,
in records from before 0.28.0, a rolling context summary, which is no
longer made).

**Tokens are the record; dollars are computed when you look.** The
**Costs** tab (`GET /api/admin/costs?days=30`) prices the recorded tokens
against the price table in `pricing.py` each time it is opened, at the
rate in effect on the day of each call. So correcting a rate corrects the
history as well, a provider's price change (a new entry with an
`effective_from` date) leaves earlier calls at the old price, and a model
with **no** rate is listed in a red *Unpriced models* box — its tokens
counted, its cost left out of every figure — instead of being shown as
$0. The figure stored with each row at the time of the call is kept but
never used.

The tab shows:

- **Month to date / the chosen window / all time** — LLM plus
  infrastructure, with the split underneath — and a 7-, 30-, 90-day or
  all-time window for the breakdowns.
- **Budget** — spend against the budget lines you set: an LLM line, an
  infrastructure line, or both, over one period (e.g. a grant's two
  compute lines and the grant period), each with a marker for how much of
  the period has passed. The infrastructure line also shows a projection
  to the end of the period. Display only: nothing is cut off when a line
  is exceeded.
- **Spend per day**, **by model** (with the rate used) and **by
  purpose** — which separates participants' turns from platform overhead
  — plus failed calls and retry attempts. Providers don't report the
  tokens of a failed attempt, so retries are counted, not priced.
- **Studies** — per study and condition: sessions finished and still to
  come, the practice and task shares, the mean cost of a finished
  session, and a projection for the outstanding sessions at those means.
  *Sessions* lists every participant session with its tokens and cost. A
  session's spend is everything its own (passwordless) account did;
  calls on its `practice-…` dialectic are the tutorial's share.
- **By account** — the fifteen largest spenders in the window.

The price table carries a "checked on" date, shown at the top of the tab.
**The provider's invoice is the final word** — check the table against the
provider's pricing page when you budget, and correct or extend it with
`ELENCHUS_PRICING_JSON`, a JSON map of model name to a rate or a list of
dated rates:

```json
{"my-model": {"input_per_1m": 1.0, "output_per_1m": 2.0},
 "claude-opus-5": [
   {"input_per_1m": 5, "output_per_1m": 25},
   {"input_per_1m": 4, "output_per_1m": 20, "effective_from": "2027-01-01"}]}
```

Model names are matched after dropping a routing prefix (`anthropic/…`)
and turning `.` into `-`, then by the longest registered name the model
starts with, so dated revisions resolve to their family.

For a grant report or a post-run record, `elenchus costs [--days N]
[--json]` prints the same report from the command line (stop the server
first — DuckDB allows one process per file).

### The infrastructure ledger

Hosting, domain and email charges can't be measured the way tokens are —
they arrive as invoices from whoever hosts the box this year. So they are
**entered by an admin, not fetched**: a ledger that doesn't care who the
host is survives a move between providers or accounts, needs no billing
credential on the server, and lets every row carry the invoice reference
a grant report asks for. It lives at the bottom of the Costs tab.

- **Entries.** A date, a category (hosting / domain / email / other), a
  vendor, a description, the amount and an invoice reference. A credit is
  a negative amount. For an invoice that isn't in dollars, enter the
  amount and currency as invoiced **and** the US-dollar figure charged to
  the budget — the exchange rate that counts is your finance office's.
  Entries are **never deleted**: *Void* takes one out of every total and
  keeps it in the ledger with your reason; *Edit* corrects one. Every
  write is logged with who made it, and an edit with each field's old and
  new value — the server log is the ledger's audit trail.
- **Recurring charges.** What you expect every month or year — the box,
  the DNS zone, the domain renewal. They are a forecast and a convenience,
  **never themselves counted as spend**: they give the monthly run-rate,
  the projection against the infrastructure budget, and a reminder when a
  past month has nothing recorded. *Record 2026-10* enters that month's
  expected charges as **estimated** entries (pressing twice is harmless);
  check each against the invoice, then edit it — put in the invoiced
  amount and reference, untick *estimated*. A price change is: end the old
  charge, add a new one.
- **LLM reconciliation.** The provider's own books beside the platform's
  — see [Reconciling with the provider](#reconciling-with-the-provider).
  A figure typed in under the category *LLM provider's own figure* (a
  month's cost read off the provider's console) works too. Either way it
  is **never added to a total**: that spend is already counted from tokens.

The infrastructure budget's projection is: what is recorded in the period,
plus what the recurring charges expected in the period but nobody has
entered, plus what they expect from tomorrow to the period's end.

### The daily spend alert

A grant's LLM line is large next to what a study costs, so a
percentage-of-budget alert would fire far too late to matter. What can go
wrong is a **runaway** — a client stuck in a loop, a script hammering the
message route, a model swapped for one ten times the price — and that
shows up as one day costing far more than a day should. So after every
recorded LLM call the platform compares today's spend (priced from tokens)
with a daily threshold: crossing it sends a `high` alert, and each further
multiple (2×, 3×, …) sends a `critical` one, so a runaway keeps announcing
itself. Nothing is said twice in a day, or again after a restart. The
first tokens of a day on a model with **no rate** send a `medium` alert,
because that spend is invisible to the check.

Set the threshold in the Costs tab (`PUT /api/admin/costs/alert`); `0`
turns it off, *Reset* returns to `ELENCHUS_DAILY_SPEND_ALERT_USD` or the
$25 default. While a day is over the threshold the tab opens with a red
banner. Alerts go where all alerts go — the server log always, email when
`ALERT_EMAIL_TO` is set. **Nothing is ever cut off**: a hard cap would end
a participant's session mid-task, which costs more than the overspend.

### Reconciling with the provider

The platform counts tokens as calls are made and prices them itself; the
provider keeps its own books. Setting the two side by side — per month and
per model, tokens as well as dollars — is how a stale rate, usage from
outside the platform on the same key, or calls that escaped recording get
noticed.

Anthropic's usage and cost reports need an **Admin API key**
(`sk-ant-admin…`). That key can manage the whole organization — members,
API keys — so **it never goes on the server**. Instead:

1. **On your own machine**, with Elenchus installed and the key in your
   environment (not on the command line, where it would land in your shell
   history):

   ```bash
   export ANTHROPIC_ADMIN_KEY=…            # from Console → Settings → Admin keys
   elenchus-provider-report --month 2026-10 \
       --workspace-id wrkspc_… --out anthropic-2026-10.json
   ```

   `--from` / `--to` take any span of UTC days; a month in progress stops
   at today. The file holds figures only — never the key.
2. **In the Costs tab**, *Import a provider report…* and pick the file. A
   fresher report for the same days replaces the older one; every upload is
   logged and listed.

The reconciliation table then shows, per month, the provider's dollars
beside the platform's **for the days the report covers**, and — click the
month — each model's tokens and dollars on both sides with a plain verdict:
*the books agree*; *tokens agree but dollars don't* (check that model's
rate); *the provider saw more tokens* (another client on the key or
workspace, calls that escaped recording, or prompt caching the usage table
doesn't count); *the platform recorded more* (the report doesn't cover
every key or workspace, or was fetched before the provider's data
settled). Costs that aren't tokens (web search, code execution) are shown
separately.

Two things to know. **Give the platform a workspace of its own**: the
provider's cost report can be narrowed by workspace but *not* by API key,
so on a shared workspace the dollars include everyone's usage
(`--api-key-id` narrows the token side only, and the file records that).
And **the Admin API is not available to individual accounts** — set up an
organization in the Console first, or use the typed-in monthly figure.
Provider days are UTC, another reason to run the server with `TZ=UTC`.

## The System tab

Everything an admin needs to keep the platform healthy without logging in
to the server (`GET /api/admin/system`):

- **Status** — the running release, database schema and the DuckDB
  version (with a red line if it is not of the major the release is made
  for — see "DuckDB" in the Operations Runbook), and when the
  server started; whether an **AI key** is set (and whether it will
  survive a restart), the sampling temperature in force, the version
  of the provider's library the server runs on, and how long a model call
  may take before the person is told to send again; whether the server is **set up to send email and
  whether its last message was accepted** (with the reason, in plain
  words, when it wasn't); the **address** a link in mail would begin
  with — red when it is not the address you are reading the page at,
  because an invitation sent then points to the wrong place — and where
  the application listens; free disk;
  and whether the **server clock** is UTC. Anything wrong is red, and says
  whether you can fix it from the dashboard or it needs server access.
- **Alerts** — the newest alerts the platform has raised, with their
  detail on click. Every dispatched alert is kept in the database (the
  newest 500), whether or not alert email is configured — see
  [Alerting](#alerting).
- **Backups** — how many are kept and how old the newest is, and **Back up
  now**. Backups stay on the server: they guard against a mistake or a bad
  upgrade, not against losing the server. Copying them elsewhere, and
  restoring one, are [server tasks](OPERATIONS.md).
- **Audit log** — who signed in, made or downloaded an export, downloaded
  a key from codes to names, opened a study's participant list, or
  uploaded a file, and when. See [The audit log](#the-audit-log).
- **Consistency check** — the drift check below, run on demand, reported as
  "everything matches" or the list to pass to whoever maintains the server.

**A failed email is never silent.** Every message goes through
`email_service.deliver`: the outcome of the latest one is shown in Status,
and a failure raises a `high` alert (`email.send_failed`) naming the
recipient — issuing an invite reports `emailed: true / false / null`, and
the Invites tab says in red when the email could not be sent (the
invitation is still valid; pass the link on by hand). The commonest cause
is an **Amazon SES account still in its sandbox**, which delivers only to
verified addresses: request production access
([`deploy/ses-production-access.md`](https://github.com/bradleypallen/elenchus-server/blob/main/deploy/ses-production-access.md)
has the request ready to paste). That alert is deliberately not itself
sent by email.

**Who the platform will email.** Only account holders, and study
participants never. Invitations, admin-issued resets and password-changed
notices need an authenticated admin or the person themselves. The two
public forms — *forgot password?* and *email me a login link* — send only
to an **active, registered account**, at most five times in fifteen
minutes, and answer identically whether or not anything was sent, so they
neither reveal who is registered nor let a stranger make the server email
someone.

When the server can't send email, the sign-in page's *forgot password?* and
*email me a login link* say so and point people to an admin — instead of
promising a message that never arrives. Reset a password from the **Users**
tab and send the one-time link yourself.

## The audit log

A study's data management plan will usually promise that sign-ins,
exports, views of the key from codes to names, and uploads are logged
with user and time. The **Audit log** card on the System tab is that log
(`GET /api/admin/audit-log`, admins only). An entry is made when someone:

| does this | it reads |
|---|---|
| signs in — a password, an emailed link, a new account, a participant link | *signed in*, and how |
| makes a study export or a research export | *made an export*: the file, how much it holds, its SHA-256 |
| downloads one of those archives | *downloaded an export*: the file |
| downloads a names key (a study's, or a research export's) | *downloaded the key from codes to names* |
| opens a study's participant list, where names sit beside codes | *looked at the participant register* — once an hour per person and study |
| uploads a file — a provider usage report, or an interview transcript | *uploaded a file* |
| downloads an interview transcript | *downloaded an interview transcript* — the participant's code, never the name |
| removes an interview transcript | *removed an uploaded file* |

Each entry carries the person's name and role **as they were at the
time**, so the log still reads correctly after an account is renamed or
closed. Filter it by kind, page back with *Show older*, and take the
whole of it with *Download JSON* — for a data steward, say.

Things to know:

- **Nothing changes an entry.** There is no edit, no delete and no
  clearing, in the interface or behind it.
- **No entry, no file.** If the log cannot be written, the export is not
  made and the download is not served. A sign-in is the one exception:
  it goes ahead, and a `high` alert (`audit_log.write_failed`) says the
  log has a fault — otherwise the fault would lock out the person who
  has to see it.
- **A session made on the server itself** — by a script, with no sign-in
  page — is in the log as exactly that.
- The log is in the database, so it is in every backup. It is not in any
  export.
- Looks at someone else's dialectic are a different log, with the reason
  given each time ([Content access](#what-an-admin-can-and-cannot-see));
  backups have their own list on the Backups card.
- Sign-ins before release 0.16.0 are not in it.

## Integrity and audit

- **Per-base integrity** — `GET /api/admin/integrity` gives a cheap,
  usage-table summary per base (calls, cost); `GET
  /api/admin/integrity/{base_id}` opens one base for full content metrics
  (|C|, |D|, tensions by status, implications, atoms, turns).
- **Drift audit** — `elenchus audit` (CLI) or `GET /api/admin/audit`
  cross-checks the platform DB against the filesystem: registered bases
  with/without files, orphaned files, and cross-DB actor references that
  point at no actor. DuckDB does not enforce foreign keys across files, so
  run this periodically.

## Backups

The server makes a backup every day (09:00 UTC unless set otherwise), by
itself after each study session, and whenever an admin presses **BACK UP
NOW** on the System tab (`POST /api/admin/backup`). A backup is one archive under
`$ELENCHUS_DATA/backups/` holding a DuckDB `EXPORT DATABASE` dump of the
platform DB and of every dialectic. With a backup key configured it is
encrypted; with a copy location configured, encrypted archives are also
copied to storage separate from the server. Archives older than the
retention period (14 days by default) are deleted in both places.

**After a study session.** A participant can't do a session again, so a
day is a long time to lose. About four minutes after a participant's text
is handed in the server makes a backup, and at least ten minutes later
another, if the questionnaires or anything else has been added since.
Sessions that end close together share one. Nobody has to press anything.
Only a session still under way can be lost with the server.

The System tab's **BACKUPS** card shows the schedule and when the next
backup is due, whether backups are encrypted, whether and where they are
copied, how long they are kept, and the last few runs. A red line says
when a session that has ended is in no backup after 45 minutes. A failed
backup, a failed copy, or a copy location without a key raises an alert.

| Variable | Effect |
|---|---|
| `ELENCHUS_BACKUP_AT` | daily time, `HH:MM` UTC (default `09:00`); `off` = no schedule, and none after a session |
| `ELENCHUS_BACKUP_KEY` | encrypts every archive; keep a copy **off the server** |
| `ELENCHUS_BACKUP_COPY_DIR` | a directory on other storage that encrypted archives are copied to |
| `ELENCHUS_BACKUP_RETENTION_DAYS` | days an archive is kept (default `14`; `0` = for ever) |

Setting these, and restoring a backup (`elenchus restore`), need access
to the server — see [Operations Runbook §7](OPERATIONS.md).

## Alerting

Operational failures (LLM outages, exhausted retries) and an unusually
expensive day (see [the daily spend alert](#the-daily-spend-alert)) are
dispatched to alert channels. Two are always on: the **console** (the
server log) and the **database**, which is what the System tab lists — so
an admin sees alerts with no log access and no mail set up. Set
`ALERT_EMAIL_TO` to also email them. Tune with:

| Variable | Meaning | Default |
|---|---|---|
| `ALERT_EMAIL_TO` | recipient; unset = console only | (none) |
| `ALERT_EMAIL_MIN_SEVERITY` | `critical`/`high`/`medium`/`low` | `high` |
| `ALERT_DEDUP_MINUTES` | dedup window per severity+category | `5` |
| `ELENCHUS_DAILY_SPEND_ALERT_USD` | a day's LLM spend that triggers an alert; `0` = off. The Costs tab's setting overrides it | `25` |
| `ELENCHUS_TEMPERATURE` | a sampling temperature for an **OpenAI-compatible provider** only, sent and recorded with each call. **Anthropic's API takes none**: nothing is sent, the provider's default (1.0) applies, and a different value set here is reported as an error and an alert, never used | (none sent) |
| `ELENCHUS_LLM_REQUEST_SECONDS` | how long one request to the model's provider may take before it is given up | `60` |
| `ELENCHUS_LLM_CALL_SECONDS` | how long a whole model call may take, retries and waits included; must stay below what the reverse proxy waits | `90` |
| `ELENCHUS_HOST` | the address the server listens on; behind a reverse proxy on the same machine use `127.0.0.1`, so that the proxy is the only way in | `0.0.0.0` (every network interface) |
| `ELENCHUS_PUBLIC_URL` | the address people use (`https://…`): the start of every link the server writes into mail. Needed when the proxy does not pass on the visitor's address | the address the request arrived at |
| `ELENCHUS_LOG_LEVEL` | how much the server writes to its log: `INFO` records every LLM call, every alert, every change to the ledger and to study settings; `WARNING` only problems | `INFO` |
| `ELENCHUS_MAX_OPEN_BASES` | how many dialectics' database files the server keeps open at once; each costs ~10 MB of memory, and one nobody is using is closed to make room (never one with a turn in progress) | `32` |
| `ELENCHUS_BASE_IDLE_SECONDS` | how long an unused dialectic stays open before it is closed; it reopens on its next use | `900` |

`critical` alerts (e.g. revoked API key) are never deduped.

## Runtime LLM settings

Model, API key, API endpoint (base URL), and protocol are set at runtime by
an admin via the **gear icon → Settings** modal (or `PUT /api/settings`,
admin-gated), without a restart. This is the intended way to provide the
key on a fresh server: log in as the bootstrap admin, open Settings, and
paste it.

Settings **persist server-side** in `platform_settings`: model, endpoint,
and protocol in plaintext; the API key **encrypted at rest** (Fernet) using
the `ELENCHUS_SECRET_KEY` master key. On restart the server loads and
applies them (persisted values override the environment). So set
`ELENCHUS_SECRET_KEY` once at deploy ([Deployment](deployment.md)) and the
UI-set key survives restarts — the plaintext key never touches the DB file
or backups, only its ciphertext does.

If `ELENCHUS_SECRET_KEY` is unset, a key entered in the modal is applied to
the running process but **not** persisted (the modal warns you, and
`GET /api/settings` reports `persistence_available: false`). `GET` never
returns the key value — only whether one is set and persisted. Setting
`ELENCHUS_API_KEY` in the environment remains a valid alternative; a
persisted key takes precedence over it at boot.

> Security boundary: the master key lives in the env file on the same host,
> so this is encryption *at rest* (protects DB files and backups), not
> protection against full host compromise. A cloud KMS/HSM holding the
> master key is the production upgrade.

## Health

`GET /healthz` is unauthenticated and cheap. Point an uptime monitor at
it and alert on two flags in the response: `llm_configured` (must be
`true`) and `phase_b_enabled` (must be `false` for the Sloan Foundation-funded study).

## Admin API reference

All routes require `require_admin` unless marked *(researcher)*.

| Method & path | Purpose |
|---|---|
| `POST /api/admin/invites` | Issue an invite (role, optional email) |
| `GET /api/admin/invites` | List invites |
| `DELETE /api/admin/invites/{token}` | Revoke an unused invite |
| `GET /api/admin/users` | List all actors |
| `PUT /api/admin/users/{id}/deactivate` | Soft-delete an actor |
| `PUT /api/admin/users/{id}/reactivate` | Restore an actor |
| `PUT /api/admin/users/{id}/role` | Change a person's role (`admin` / `researcher` / `user` / `judge`) |
| `GET /api/admin/costs?days=N` | Cost dashboard report (N = 0 for all time) |
| `PUT /api/admin/costs/budget` | Set (`llm_usd` and/or `infra_usd`, `period_start`, `period_end`, `label`) or clear (`{}`) the budget |
| `GET`/`POST /api/admin/costs/ledger` | List the ledger (entries + recurring charges) / record an entry |
| `PUT /api/admin/costs/ledger/{id}` · `POST …/{id}/void` | Correct an entry / void it (`{"reason": …}`) |
| `POST /api/admin/costs/ledger/record-recurring` | Enter a month's (`{"month": "2026-10"}`) expected recurring charges as estimated entries |
| `POST /api/admin/costs/recurring` · `PUT …/{id}/end` | Add a recurring charge / stop expecting it after `ends_on` |
| `PUT /api/admin/costs/alert` | Set the daily spend alert threshold (`{"daily_usd": 25}`; `0` off; `null` default) |
| `POST /api/admin/costs/provider-report` | Upload a provider report written by `elenchus-provider-report` |
| `GET /api/admin/usage?days=N` | Older cost/usage rollup (same read-time pricing) |
| `GET /api/admin/integrity` · `/{base_id}` | Per-base integrity summary / detail |
| `GET /api/admin/audit` | Platform ↔ filesystem drift |
| `GET /api/admin/system` | System tab: release, AI/email configuration (no secrets), the address in mailed links and where the server listens, disk, backups, recent alerts |
| `GET /api/admin/audit-log?group=&limit=&before_id=` | The audit log: sign-ins, exports, views of the key, uploads (`group` = `logins` / `exports` / `key_views` / `uploads`) |
| `POST /api/admin/backup` · `GET` | Run a backup / list archives |
| `PUT`/`GET /api/admin/study/{study_id}/config` *(researcher)* | Set up / read a study (topics, session gap, task length) |
| `GET /api/admin/study/{study_id}/exports` · `…/{name}` *(researcher)* | List a study's exports / download an archive |
| `GET /api/admin/study/{study_id}/exports/{name}/pseudonyms` | Download the names key for an export (**admin only**) |
| `POST`/`GET /api/admin/study/{study_id}/participants` *(researcher)* | Enroll a participant (both links) / roster |
| `GET`/`POST /api/admin/study/{study_id}/transcripts` | Interview transcripts: list (never the text) / upload one (`participant_id`, `interview_date`, `content`, `audio_deleted`) — **admin only** |
| `GET /api/admin/study/{study_id}/transcripts/{id}` · `POST …/audio-deleted` · `POST …/remove` | Download a transcript / confirm the audio is deleted / remove it with a `reason` — **admin only** |
| `POST /api/admin/study/sessions/{id}/interrupt` *(researcher)* | Close an abandoned session |
| `POST /api/admin/study/sessions/{id}/deviations` *(researcher)* | Log a protocol deviation (`kind`, `note`, optional `minutes`) |
| `POST /api/admin/study/sessions/{id}/clock/pause` · `…/resume` *(researcher)* | Stop / start a session's task clock; the pause's length is stored at resume |
| `POST /api/admin/study/sessions/{id}/clock/give-back` *(researcher)* | Give back time lost (`minutes`, `reason`, `kind` = `technical_failure` / `interruption`) — under half the task in all; logs the deviation in the same act |
| `GET /api/admin/study/{study_id}/consent` · `POST …/consent/form` *(researcher)* | A study's consent form and how many participants have given consent / upload the form (`content`) |
| `GET /api/admin/study/{study_id}/participants/{id}/consent` · `POST …/consent/link` · `POST …/consent/researcher-statement` *(researcher)* | A participant's completed consent form / make their consent link, or ask again with a `reason` / make the researcher's statement |
| `GET`/`POST /api/consent/{token}` *(public — the participant's consent link)* | The consent form to complete, or what was agreed / submit it (`answers`, `typed_name`) |
| `GET /api/participant/{token}` · `POST …/consent` *(public — the participant's one personal link)* | Their own page: the consent form or their copy of it, and whether each of their sessions can be started / submit the consent form |
| `GET` / `POST /api/admin/study/{study_id}/checklist` · `POST …/checklist/open-pass` *(researcher)* | The coverage checklist / upload it / open the checklist pass, after which judges are shown it and nothing more is assigned |
| `GET` / `POST /api/judge/checklists` *(judge)* | The checklist pass: each text with its topic's points / answer one text |
| `GET /api/judge/consent` · `POST /api/judge/consent/{form_id}` *(judge)* | The judges' consent forms still to complete and the judge's copies / submit one |
| `GET /api/admin/study/{study_id}/judges/{judge_id}/consent` · `POST …/ask-again` *(researcher)* | A judge's completed consent form / set it aside, with a `reason`, so the judge is asked again |
| `GET` / `POST /api/admin/study/{study_id}/protocol-log` *(researcher)* | The study's protocol log: deviations, withdrawals and data requests / add an entry |
| `GET` / `POST /api/admin/study/{study_id}/release` · `GET …/releases/{name}` *(admin)* | Preview, build and download the open release — what of a study may be published |
| `GET` / `POST /api/participant/{token}/material` *(public — the participant's link)* | Their own material for review before release / their choices |
| `POST /api/admin/study/{study_id}/participants/{id}/withdraw` · `POST …/judges/{judge_id}/withdraw` *(researcher; an erasure: admin)* · `GET …/withdrawals` *(researcher)* | Record a withdrawal, with the data kept or erased / the study's withdrawal log |
| `POST /api/admin/study/{study_id}/participants/{id}/page` *(researcher)* | Make the personal link of a participant enrolled before they existed |
| `GET`/`PUT /api/admin/study/{study_id}/model` · `POST …/model/check` *(researcher)* | A study's designated model and whether it is active / designate one (a change needs a `reason`) / ask the provider which model answers |
| `GET /api/admin/study/{study_id}/probe` · `POST …/probe/set` · `POST …/probe/runs` · `GET …/probe/runs/{id}` *(researcher)* | The probe set, baseline and runs / upload the set (`content`) / start a run (`purpose`, `block`) / one run's items |
| `GET`/`POST /api/admin/study/sessions/{id}/log` *(researcher)* | The session log: the sheet read from the record / save the administrator's entry (`consent_confirmed`, `remarks`); every entry is kept |
| `GET /api/admin/study/judges` *(researcher)* | Judge accounts |
| `GET /api/admin/study/{study_id}/texts` · `POST …/text-assignments` *(researcher)* | Submitted texts + panel progress / assign texts to a judge |
| `POST /api/admin/study/tokens` *(researcher)* | Issue a single participant link (test links, one-offs) |
| `GET`/`DELETE /api/admin/study/tokens[/{token}]` *(researcher)* | List / void tokens |
| `POST /api/admin/study/{study_id}/export` *(researcher)* | Export a study |
| `GET /api/admin/study/surveys` *(researcher)* | Cohort questionnaire view |
