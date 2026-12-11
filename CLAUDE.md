# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

Elenchus is a dialectical knowledge base construction system implementing the Elenchus protocol (Allen 2026). A human respondent develops a bilateral position [C : D] (commitments and denials) through Socratic dialogue with an LLM opponent. Accepted tensions become material implications in a NMMS material base satisfying Containment.

## Commands

```bash
# Install (editable, for development)
pip install -e ".[dev]"

# Bootstrap the first admin (one-time per install)
elenchus admin create --email admin@local --name "Admin"

# Run web server (serves API + static frontend)
elenchus                            # or: uvicorn elenchus.server:app --reload
elenchus serve --port 9000 --model claude-opus-4-6

# Migrate legacy single-user dialectics into the multi-user layout
elenchus migrate-legacy [--admin-email admin@local] [--create-admin]

# Cross-check platform DB ↔ filesystem
elenchus audit

# Check that a backup can be restored / rebuild a data directory from one
elenchus restore ARCHIVE --verify-only
elenchus restore ARCHIVE --into NEW_EMPTY_DIR [--key-file FILE]

# Run CLI REPL (in-memory) — bypasses platform DB
elenchus-cli --name "Topic"

# Run CLI REPL (persistent)
elenchus-cli --db my_inquiry.duckdb --name "Topic"
```

When starting the server, source `~/.zshrc` first to pick up `ANTHROPIC_API_KEY` and other env vars: `source ~/.zshrc 2>/dev/null; elenchus`

```bash
# Lint
ruff check .
ruff format --check .

# Run tests
pytest -v
```

## Environment Variables

- `ELENCHUS_API_KEY` — LLM API key (also accepts `ANTHROPIC_API_KEY`)
- `ELENCHUS_MODEL` — LLM model (default: `claude-opus-4-6`)
- `ELENCHUS_BASE_URL` — API base URL for OpenAI-compatible providers (e.g. `https://openrouter.ai/api/v1`)
- `ELENCHUS_PROTOCOL` — API protocol: `anthropic` or `openai` (auto-detected from base URL)
- `ELENCHUS_DATA` — directory for `.duckdb` files (default: `./dialectics`)
- `PORT` — server port (default: `8741`)
- `SESSION_COOKIE_SECURE` — set to `true` behind HTTPS in production
- `BCRYPT_ROUNDS` — bcrypt cost factor (default 12; tests use 4 for speed)
- `ELENCHUS_ADMIN_PASSWORD` — non-interactive password for `admin create`
- `ELENCHUS_SECRET_KEY` — master key (any long random string) used to
  encrypt the admin-set LLM API key at rest in `platform_settings` (see
  `secretbox.py`). Unset = the UI-set key is held in memory only and lost
  on restart; non-secret settings (model/endpoint) persist either way.
- `ELENCHUS_BACKUP_KEY` — encrypts every backup archive (`backup_crypto.py`;
  any long random string, ≥ 20 characters — a shorter one makes backups
  **fail**, never fall back to plain). Unset = archives are plain and stay
  on the machine. A different secret from `ELENCHUS_SECRET_KEY`, and it
  must also be kept **off the server**: it is what opens the copies.
- `ELENCHUS_BACKUP_AT` — daily time of the scheduled backup, `HH:MM` **UTC**
  (default `09:00`); `off` = no schedule. See "Backups".
- `ELENCHUS_BACKUP_COPY_DIR` — a directory on storage separate from the
  machine (a mounted share) that **encrypted** archives are copied to.
  Never created by the server; a plain archive is never copied there.
- `ELENCHUS_BACKUP_RETENTION_DAYS` — days an archive is kept, locally and
  in the copy (default `14`; `0` = for ever; the newest is always kept).
- `ELENCHUS_ENABLE_PHASE_B` — opt in to the theory-articulation speech acts
  (`ASSERT_IMPLICATION` / `INTRODUCE_BEARER` / `RETRACT_IMPLICATION`).
  **Off by default** so the live message route matches the Sloan proposal's
  Elenchus-condition speech-act vocabulary exactly. Set to `1`/`true`/`yes`/
  `on` outside study contexts.
- `ELENCHUS_TASK_MINUTES` — the **default** intended length of a study's
  main task (default `60`); a study's own *Length of the main task*
  (`study_configs.task_minutes`, Study tab) overrides it. Drives the writing pane's clock and its two **soft**
  warnings (ten minutes before, and at, the limit) and its **hard stop**:
  at the limit the text is submitted as it stands and the session moves on.
  Set low (e.g. `10`) for training runs and demos.
- `ELENCHUS_PRICING_JSON` — JSON object mapping model → `{input_per_1m,
  output_per_1m}` USD rates, or a list of such rates each with an
  `effective_from` date. Replaces that model's entries in `pricing.py`.
  Costs are priced at read time, so a corrected rate corrects history.
- `ALERT_EMAIL_TO` — recipient for the email alert channel. Unset = console-only.
- `ALERT_EMAIL_MIN_SEVERITY` — `critical|high|medium|low` (default `high`).
- `ALERT_DEDUP_MINUTES` — dedup window for repeated alerts (default `5`).
- `ELENCHUS_DAILY_SPEND_ALERT_USD` — a day's LLM spend that triggers an
  alert (default `25`; `0` = off). The Costs tab's setting overrides it.
- `ELENCHUS_TEMPERATURE` — sampling temperature sent on **every** LLM call
  (default `1.0`, the providers' own default) and recorded with it; the
  study freezes it. Unset/empty/nonsense = default.
- `ELENCHUS_LOG_LEVEL` — level for the app's own loggers (`INFO` when
  serving, `WARNING` for the one-off subcommands). `main()` calls
  `logging.basicConfig` because uvicorn configures only its own loggers;
  before 0.8.4 every `logger.info` in the app was silently dropped.
- `ELENCHUS_PROMPT_DIR` — a directory of prompt files (`elenchus.md`,
  `baseline.md`, `phase_b.md`, same header format as the packaged ones)
  that a **development instance** runs instead of the packaged prompts;
  each turn records the override's label and hash. Refused at startup —
  logged at ERROR, packaged prompts used — on an instance with a seeded
  study. See `docs/prompts.md` and "LLM System Prompt Notes".
- `ELENCHUS_MAX_OPEN_BASES` / `ELENCHUS_BASE_IDLE_SECONDS` — how many
  per-base DuckDB files the server keeps open (default `32`) and how long
  an unused one stays open (default `900`); see `db/registry.py`. Each
  open base is ~10 MB, so size the bound to the box's memory.
- `ANTHROPIC_ADMIN_KEY` — read **only** by `elenchus-provider-report`, on
  an admin's own machine. Never set it on the server.

## Architecture

```text
src/elenchus/
├── server.py ──→ auth.py / invites.py        (Phase A platform layer)
│       ↓
│   db/registry.py  ──→  platform.duckdb       (actors, sessions, bases, invites)
│       ↓                bases/{actor_id}/*.duckdb
│   dialectical_state.py
│       ↓
│   material_base.py ──→ opponent.py ──→ LLM API
│       ↓
│   migrations/{platform,base}/*.sql
├── audit.py · backup.py · legacy.py           (operational tools)
├── backup_crypto.py · backup_schedule.py       (the encrypted archive format; the daily run)
├── restore.py · duckdb_dump.py                 (`elenchus restore`; dumps that load again)
├── turn_log.py                                 (append-only research capture)
├── content_access.py                           (an admin's read-only, reasoned, logged view of a dialectic)
├── audit_log.py                                (sign-ins, exports, views of the names key, uploads: who and when)
├── interview_transcripts.py                    (the interview's transcript, uploaded by an admin; the audio-deleted confirmation)
├── session_clock.py · session_log.py           (pausing the task clock, time given back; the administrator's log of a session)
├── notice.py · research_export.py              (the versioned notice + research-use choice; the opted-in export)
├── pricing.py · costs.py                       (dated price table; read-time cost report)
├── cost_ledger.py                              (admin-entered infrastructure charges)
├── cost_alerts.py                              (daily LLM spend alert)
├── provider_report.py                          (provider's own usage/cost: off-box fetch, upload, reconciliation)
├── email_service.py                            (invites + magic links)
├── static/index.html                           (React 18 + Babel, single file)
├── cli.py                                      (CLI REPL, bypasses platform DB)
└── pdf_report.py
```

**Layered bottom-up:**

1. **material_base.py** — Definition 5: `B = ⟨L_B, |∼_B⟩`. DuckDB-backed atomic language and base consequence relation. Derivability is delegated to pyNMMS (`NMMSReasoner`), which implements correct nonmonotonic proof search (no Weakening, no Cut) per Hlobil & Brandom 2025. An in-memory pyNMMS `MaterialBase` mirrors the DuckDB state, synced incrementally on `accept()`/`add_atoms()` and rebuilt from `base_sequents` after `reject()`. pyNMMS ≥0.6.2 only accepts identifiers or quoted atoms `<...>`, so natural-language atoms are quoted at that boundary only (`quote_atom` / `to_nmms_sentence` / `unquote_atoms`; `<`, `>`, `%` percent-escaped) — DuckDB always stores the plain sentence, and `derive_with_trace` returns an Elenchus `DerivationResult` with unquoted trace lines. Utility functions `set_to_str`/`str_to_set`/`fmt_set` for serializing frozensets to DuckDB strings.

2. **dialectical_state.py** — Definition 4: `S = ⟨[C : D], T, I⟩`. Wraps `MaterialBase` and adds DuckDB tables for positions (commitments/denials), tensions, and conversation history. The mapping: `L_B = C ∪ D`, `|∼_B = I ∪ Cont`.

3. **opponent.py** — The LLM oracle. Sends full formal state + windowed conversation history to the LLM API (Anthropic or OpenAI-compatible via `_chat()` abstraction), expects structured JSON with `speech_acts`, `new_tensions`, and `response`. Applies state transitions via `_apply()`. Protocol auto-detected from `base_url` or set explicitly. Periodically generates conversation summaries (every 20 stored messages) to keep the context window manageable. Also generates analytical summaries for PDF reports via `generate_summary()`.

4. **db/registry.py** — Process-wide owner of all DuckDB connections. Holds the platform DB open for the lifetime of the server; per-base files are loaded lazily into a **bounded LRU** (`BaseHandle` per name, each with an `asyncio.Lock` for write serialization) and **closed again when nobody is using them**: each open base costs ~10 MB, so a sweep — after every open, on every `hold()` release, and every `SWEEP_INTERVAL_SECONDS` from the lifespan task — closes handles idle for `ELENCHUS_BASE_IDLE_SECONDS` (default 900) and, above `ELENCHUS_MAX_OPEN_BASES` (default 32), the least recently used, **never** one whose lock is taken, whose pin count is above zero, or that was looked up within `EVICT_GRACE_SECONDS` (a sync route may still be using it). Code that keeps a state across a long wait *without* the lock must pin it with `with reg.hold(name) as handle:` (the message route and report generation do, across the LLM call); a one-off read of a base (backup, export, integrity) uses `hold(name, transient=True)` so the base is closed on release instead of staying warm. Closing happens under the registry lock, through the one close path, so a reopen can't overlap a close. `db_path(name)` resolves through `platform.bases` to `bases/{owner_id}/{name}.duckdb`. Single-writer-per-file is a hard constraint of DuckDB; the server runs as one process. Migration to Postgres swaps this module out.

5. **auth.py / invites.py / email_service.py** — Phase A platform layer. bcrypt password hashing, session tokens (`secrets.token_urlsafe`), magic-link login, invite issuance/consumption. `current_actor` and `require_admin` FastAPI dependencies gate every protected route. **The platform emails only account holders** (never study participants), and the two public forms that can trigger mail — *forgot password?* and *email me a login link* — send only to an active, registered account, rate-limited (`auth.magic_link_recipient`, `auth.reset_rate_limited`), while answering identically either way: not revealing who is registered is the response's job and never a reason to email a stranger. Any new route that sends mail must keep that property — `deploy/ses-production-access.md` promises it to AWS. An admin can move a person between `admin` / `researcher` / `user` / `judge` (`PUT /api/admin/users/{id}/role`, the Users tab's kind menu) — never their own role, the last active admin, a platform identity, or a judge with assigned work (that would unblind their ratings); sessions resolve the actor row per request, so a role change needs no re-login. `EmailService` has Console (logs) and SMTP backends.

6. **server.py** — FastAPI app. Routes under `/api/auth`, `/api/admin`, `/api/sessions` (primary, session-keyed) and `/api/dialectics` (retained name-keyed alias for the study-participant flow + back-compat). Each `/api/sessions/{id}/*` route resolves `session_id → base` via `_resolve_session_base(id, actor)` and delegates to the name-keyed handler; both return 404 (not 403) for non-owners to avoid leaking that a name/session exists — **and an admin is a non-owner like any other** (see Content Access). See `docs/session-api-migration.md`.

7. **audit.py / backup.py / legacy.py** — Operational tooling. `backup.py` is the whole backup pipeline (snapshot → encrypt → retention → copy off the machine → record; see "Backups"), with `backup_crypto.py`, `backup_schedule.py`, `restore.py` and `duckdb_dump.py` beside it. `audit.py` reports drift between platform DB, the filesystem, and per-base actor refs. `legacy.py` powers `elenchus migrate-legacy`.

8. **migrations/runner.py + migrations/{platform,base}/*.sql** — Numbered, forward-only SQL migrations with `-- version: N` headers. Platform migrations run at FastAPI lifespan startup; per-base migrations run on `MaterialBase.open` / `MaterialBase.create`. See `migrations/README.md` for the workflow.

9. **pdf_report.py** — Generates PDF reports of dialectics using fpdf2. Includes summary, bilateral position, tensions/implications, material base report, and conversation transcript. Converts Markdown formatting to HTML for rendering via `_md_to_html()`.

**static/index.html** — Single-file HTML/CSS/JS frontend (no build step). React 18 + Babel (in-browser transpilation). `<AuthGate>` wraps the app and swaps in Login / Signup / MagicLink forms on 401. An `<AuthContext>` exposes `actor` and `logout` to children. Admins see an ADMIN button in the home header that opens a seven-tab dashboard (Invites + Users + Study + Judging + Dialectics + Costs + System); researchers see a STUDY button that opens the same dashboard with only the Study and Judging tabs (the ones that drive the researcher-gated study routes). There is no Settings tab — runtime LLM settings live in the gear-icon modal (`PUT /api/settings`). Supports dark/light themes, font scaling, and custom colors (persisted in localStorage).

**cli.py** — Standalone CLI REPL. Bypasses the platform layer entirely: same `Opponent` + `DialecticalState` stack, no auth, no server needed. Supports slash commands (`/state`, `/tensions`, `/derive`, etc.).

## Key Domain Concepts

- **Bilateral position [C : D]** — C = commitments (accepted propositions), D = denials (rejected propositions)
- **Tension** — A proposed incoherence `{gamma} |~ {delta}` where gamma draws from C; stored with status open/accepted/contested
- **Material implication** — An accepted tension becomes an assessment in the base consequence relation
- **Speech acts** — COMMIT, DENY, RETRACT, REFINE, ACCEPT_TENSION, CONTEST_TENSION
- **Derivability** — Checked by pyNMMS's `NMMSReasoner`: backward proof search with Containment (Ax1), exact base consequence match (Ax2, no Weakening), and 8 Ketonen-style propositional rules. Returns an Elenchus `DerivationResult` (`derivable`, `trace`, `depth_reached`, `cache_hits`) with a human-readable trace; a malformed query raises `QuerySyntaxError`. Invoked on-demand via `/derive` (CLI and API), never automatically during the dialectic flow.

## UI Action Flow (Two-Phase Pattern)

Accept, contest, and retract actions from the UI use a two-phase flow:

1. **Phase 1** — Direct API call (`POST /tensions/{tid}` or `/retract`) mutates state immediately. Columns update instantly.
2. **Phase 2** — Follow-up `POST /message` sends a natural-language description of the action to the opponent. The opponent responds conversationally (acknowledging the decision, discussing implications, potentially proposing new tensions).

The follow-up message includes the substance of the tension/proposition (not just the ID) so the opponent can engage meaningfully. An inline `[NOTE: ...]` is injected into the user content to prevent the opponent from saying "that's already been done" (since the state was updated before the message).

All interactive buttons (accept, contest, retract ×) are disabled while `loading` is true.

## LLM System Prompt Notes

**The prompts are files, not constants** (`src/elenchus/prompts/`, one per family — `elenchus.md`, `baseline.md`, `phase_b.md` — each a `---` header with `family` / `version` / `date` / `changed` and then the text byte for byte; `prompts.py` is the loader). The `version` is a label `family/YYYY-MM-DD`. `opponent.py` keeps `SLOAN_SYSTEM_PROMPT` / `BASELINE_SYSTEM_PROMPT` / `PHASE_B_SYSTEM_PROMPT` as the *packaged* text (`prompts.packaged`), but the runtime paths (`Opponent._system_prompt`, `baseline_system_prompt`, `_prompt_identity`) go through `prompts.load`, which honours **`ELENCHUS_PROMPT_DIR`** — a directory of same-named files for a development instance — unless the lifespan's `_settle_prompt_override` refused it because a `study_configs` row has an `allocation_seed` (a registered study's prompt is frozen; refusal is logged at ERROR and the packaged text runs). Every turn records `system_prompt_name` (`sloan` / `baseline` / `phase_b`), `system_prompt_version` (base migration `0006`) and `system_prompt_sha256` of the text as sent (the baseline's includes the topic); the export manifest's `versions.prompts` and `GET /api/admin/system` → `prompts` carry the labels, hashes and whether an override is active. **`tests/test_prompts.py` pins each family's label and hash** — a prompt edit must change the file's `version`, the pins, the history table in `docs/prompts.md` and the changelog together; never edit a prompt's text under an existing label.

The Elenchus opponent prompt includes (`elenchus/2026-10-07`):
- **THE TEXT** — the respondent's written draft is the authoritative statement of their position: the first draft is the positum, changes to the draft are speech acts marked `"source": "text"`, tensions may be raised within the draft and against the position, and the opponent never writes prose for the respondent. The baseline (`baseline/2026-10-07`) sees the draft and may draft prose — the natural comparator (decision 2 of the design note).
- **UI-DRIVEN ACTIONS** section — instructs the LLM not to re-issue speech acts for actions already applied via UI, and to respond substantively rather than noting the state was already updated
- **PROPOSITION QUALITY** — clean, atomic, declarative sentences only; no metadata annotations
- **TENSION CONSTRUCTION** — gamma must be verbatim from C; delta should preferentially target propositions in D

## Persistence

The data directory (`$ELENCHUS_DATA`, default `./dialectics/`) holds:

- `platform.duckdb` — `actors`, `auth_sessions`, `magic_links`, `invites`, `bases`, `sessions`, `usage`, `platform_settings`, `backup_runs`, `meta` (schema version), plus the study tables. Held open by the registry for the server's lifetime.
- `bases/{actor_id}/{name}.duckdb` — one per dialectic, owned by `actor_id`. Tables: `meta`, `atoms`, `assessments`, `positions`, `tensions`, `conversation`, `cases`, plus the append-only capture tables `turn_log` and `state_events` (see Research Capture). Sets are serialized as sorted comma-separated strings (with `\x1e` for new entries). The `base_sequents` view computes the active consequence relation from `current_assessments` (which filters on `status='active'`).
- `backups/elenchus-{YYYYmmdd-HHMMSS}.tar.gz[.enc]` — one archive per backup run (UTC in the name; `.enc` when `ELENCHUS_BACKUP_KEY` is set): `EXPORT DATABASE` dumps of the platform DB and every base, plus `manifest.json`. See "Backups".

Cross-DB integrity (per-base `contributor_id` / `actor_id` referencing `platform.actors`) is enforced at the application layer; DuckDB does not honor FKs across files. `elenchus audit` reports drift.

## Research Capture

The study's formal analysis (NMMS, RDF translation) is done **offline from captured data**, so anything not recorded during a session is unrecoverable. `turn_log.py` owns two append-only per-base tables (migration `base/0003`):

- **`turn_log`** — one row per LLM exchange in either condition, *including failed calls* (`outcome='llm_error'`): the respondent's message, exactly what the LLM was shown (`request_content`, `state_before`), its verbatim output (`raw_text` — `conversation` only keeps the cleaned prose), which recovery path parsed it (`parse_strategy`), the parsed payload, `state_after`, the system prompt's name + SHA-256, model / latency / tokens / attempts, and — base migration `0005`, for the study's model-stability protocol — the call's **identity**: `response_model` (what the provider says it used; the requested name may lack the release date), `request_id`, and the `temperature` / `max_tokens` sent. `usage` carries `response_model` / `request_id` too (platform migration `0017`). `integrity.json` lists a session's `requested_models` and `models_seen`; a participant whose two sessions differ is a straddled pair. The export manifest records `versions` (elenchus, pyNMMS, DuckDB, platform schema, rubric, export format) — the registration's "frozen as" table.
- **`state_events`** — one row per state transition or attempted transition, with `source` (`opponent` / `ui` / `direct`), `turn_id`, `actor_id`, and `outcome` (`applied` / `noop` / `dropped`). `positions` is an upsert and retractions carry no timestamp, so this is the only history of the position.

Events are written **inside the `DialecticalState` mutators**, not by their callers, so no code path can bypass capture. A new mutator must call `self._log_event(...)`; a new caller should pass `event=EventContext(...)` to say who is behind the change (the UI action routes pass `source="ui"`; the opponent passes `source="opponent"` with the turn id). A speech act that `_apply` drops (Phase B firewall, malformed) is logged there as `dropped`. Turn rows and their events are written inside the turn's transaction — a rolled-back turn leaves no log. Both tables are in the study export (`turn_log.json`, `state_events.json`, pseudonymized) and summarized under `capture` in the integrity report, where `uncaptured_assistant_turns` should be 0 for any session run after the migration.

## Partner Strip

`<PartnerStrip>` (sign-in `AuthShell`, home, participant `StudyShell` — never the working interface) renders `static/partners.json`: per partner `name`, `title`, `caption`, `url` (https), `logo` (a file in `static/logos/`, or `null` → shown as a text link), plus a top-level `funding` sentence (the Sloan acknowledgement; `link_text` + `url` link the funder's name). Universities are written out in full — never "UvA" / "VU" — and a lab's logo carries its university as the `caption`. Logos come **from the organisations, with permission** — never redraw or fetch one; `static/logos/README.md` has the rules. `tests/test_partners.py` fails on a named-but-missing logo, an orphan logo file, or a non-https link. `sw.js` deliberately skips `/static/partners.json` and `/static/logos/` so edits aren't pinned by the cache-first rule.

## Study Text (the judged artifact)

Each study participant writes a short prose introduction to a topic, in their own words, while working with the LLM; an expert panel rates **that text** (absolute ratings on coverage, correctness, concision, and whether the reasoning holds together). The LLM-generated structured report of the earlier design was retired in 0.12.0 (its tables from platform migration `0006` remain, unused). Formal analysis (NMMS, RDF) is offline, from the capture log.

- **Topic** — `participant_session_tokens.topic_title` / `topic_brief` (platform migration `0009`). The task base is named after `topic_title`; `baseline_system_prompt(topic)` tells the baseline assistant.
- **The first draft is the positum** (`design-notes/text-as-positum.md`, 0.14.0): a study base takes no message until a `positum` snapshot exists (`_draft_for_turn` → 409 `positum_required`); `POST /api/study/session/positum` stores the latest draft as that snapshot once it meets `study_text.positum_ready` (50 words or 3 sentences; 20/2 in the tutorial; 422 `positum_short`) and sends it as the opening turn (`positum=True`: the opponent sees it as RESPONDENT'S FIRST DRAFT, the baseline as "Here is my first draft"). Every later study turn carries `draft` (latest snapshot) and `previous_draft` (the snapshot of the last turn's `turn_log.draft_snapshot_id`, base migration `0007`) through `Opponent._draft_section`; the ordinary interface passes nothing and is unchanged. A speech act the opponent returns with `"source": "text"` is logged with `EventContext(source="text")`. The session payload carries `positum_done` / `positum_min`; the frontend locks the message box and puts BEGIN DIALOGUE in the writing pane, flushes the autosave before any turn (`flushDraft`), and folds the first user message as the positum. The sim's drivers write a positum first.
- **Writing pane** — `<WritingPane>` in `static/index.html`, shown to participants in `tutorial` (practice base) and `active` (task base), same in both conditions. Autosaves via `PUT /api/study/session/text`; drafts are append-only `text_snapshots`, editor events (`paste` = length only, `soft_warning_shown`) are `editor_events` (base migration `0004`, `study_text.py`). The text routes are `async` and take the per-base lock so a save can't land inside an opponent turn's transaction.
- **Finish** — `POST /api/study/session/finish` stores a `submit` snapshot, writes the platform `study_texts` row (once per session) and moves `active → post_session`. The generic `advance` route refuses `post_session` without a submitted text.
- **Clock and hard stop** — `_study_session_payload` returns `state_elapsed_seconds` (on the main task: **time on the task**, the database clock's figure less pauses and time given back — `_task_clock`, see "Session Clock and Session Log"), `paused`, `task_minutes` and `soft_warning_minutes`; the pane ticks locally from that anchor and not at all while paused. At the task length the task **ends by the clock** (Registered Report §2.4): `GET /api/study/session` finalizes an overdue `active` session (`_end_task_by_timeout`: a `timeout` snapshot of the last saved draft — possibly empty, logged at WARNING — the `study_texts` row, `active → post_session`, `study_texts.submitted_by = 'timeout'` — platform migration `0018` — from which the payload's `timed_out` is read), and every route that would change the task or its text refuses after the limit with 409 `task_ended`, which sends the page back to that GET. **A study base is frozen once its session leaves the state that uses it** (`_refuse_if_closed`: the practice base outside `tutorial`, the task base outside `active`) — the archived base is the state at submission and is never edited afterwards.

## Text Judging

The panel judges **pairs** — a participant's two submitted texts, one per session — as the study's registration describes (§2.5–2.6): each judge sees a pair as *Text A* / *Text B* with the labels drawn per (participant, judge), gives each text **absolute** ratings on four dimensions (`coverage`, `correctness`, `concision`, `reasoning`, 1–7) with a **one-sentence justification per dimension** (required), **ranks** the pair, and — only once every pair in their queue is completed — **guesses** each text's condition with a confidence. The ranking is the fallback primary outcome if the reliability gate fails, which is why it must exist. `text_judging.py` holds the versioned rubric (`RUBRIC_VERSION` = `2`; **bump it on any wording change**, it is stamped on every rating, ranking and guess), `validate_ratings` and `validate_justifications`. **Participants are told the four dimensions** (RR §2.5): `STUDY_RATED_ON` in `static/index.html` names them in the rubric's words, on the welcome page and at the end of the task brief beside the editor; `tests/test_study_ui_guards.py` ties that sentence to `DIMENSIONS`, so renaming a dimension means changing the brief too. Tables (platform migration `0020` on top of `0011`): `text_pair_assignments` (one per participant × judge, `position` orders that judge's queue at random, `label_a_text_id` / `label_b_text_id`, `status` completed once both texts are rated and the pair ranked), the per-text `text_assignments` rows under each pair (`pair_id`) with `text_ratings` (every submission kept, `justifications` JSON; `latest_text_rating` counts), `text_pair_rankings` and `text_condition_guesses` (every submission kept; the newest counts). Researcher routes: `GET /api/admin/study/judges`, `GET /api/admin/study/{id}/texts` (unblinded metadata + progress in pairs and guesses, `pairs_available`, no content), `POST /api/admin/study/{id}/text-assignments` (default: every participant with **both** texts whom the judge doesn't have yet — idempotent; `participant_ids` for a subset). Judge routes: `GET /api/judge/rubric`, `GET /api/judge/pairs` (queue + `guessing` status), `GET /api/judge/pairs/{pair_id}`, `POST …/rate` (`label`, `ratings`, `justifications`), `POST …/rank` (`preferred`; both texts must be rated), `GET|POST /api/judge/guesses` (open only when the queue is done; the list carries each text's topic **and content**, so the guess is made with the text in view). **The judge view must never carry** the condition, participant code, period, session id or text id — the pair id is the only identifier, and it is the judge's own; `tests/test_text_judging.py::TestJudgeView::test_view_is_blinded` and the sim's `blinding_no_leak` probe guard this; the rubric block's guess options are the only place the condition vocabulary appears. Export: `text_judging.json` (unblinded analysis set: `texts` with per-text ratings, `pairs` with labels and rankings, `condition_guesses`). The paired-report flow of migration `0006` (`judge_packages`, `judge_assignments`, `judge_ratings`, `study_reports`) was **removed in 0.12.0** — routes, `study_reports.py`, UI, export files — because `generate-report` let a researcher send a participant's dialogue to the model outside the access policy; the tables stay (forward-only migrations) and `pdb.count_judging_assignments` still counts their rows so an old judge can't be unblinded by a role change. Don't bring the flow back through a new route.

## Enrollment (crossover design)

Each participant does two sessions — one per condition, a different topic each time. `study_configs` holds a study's two topics (A, B) and `min_gap_hours`; `study_participants` holds one row per *person* (code `P01…`, `first_condition`, `first_topic`, `allocation`); tokens carry `participant_id` + `period` (platform migration `0010`). `POST /api/admin/study/{id}/participants` allocates the cell and issues **both** links. A study marked `development` (platform migration `0024`, see Content Access) enrolls the same way but can never be seeded. Allocation is permuted-block randomization over the 2×2 of (first condition × first topic) — pure functions in `study_enrolment.py`; manually-placed participants are excluded from the blocks. **With an allocation seed** (`study_configs.allocation_seed`, platform migration `0021`, set once via `POST /api/admin/study/{id}/allocation-seed` before the first block enrollment, meant for a team member who won't run sessions) the list is `allocation_list(seed, n)` — deterministic permuted blocks from `random.Random(seed)`, hashed by `allocation_hash` over the sequence letters A–D — a participant's cell is `cell_at(seed, block_index)`, **the sequence is concealed** (`revealed_at` NULL: the roster row says so and carries neither cell nor links, and the cell balance ignores it) until `POST …/participants/{pid}/schedule` reveals it and issues both links; the seed itself never leaves the server through the API (`_public_config` strips it; the export's `allocation.json` carries the hashes and sequences, the names-key side file the seed). Without a seed, enrollment draws with `next_cell` and reveals at once. **A token still owns its own passwordless actor** (the session's identity, owner of that session's bases); the participant row is the person's identity and is what links the two sessions in the export. `pdb.second_session_gate` keeps a period-2 link shut (HTTP 409 with a `user_message`) until the period-1 session is terminal and the gap has passed — checked only when a `scheduled` token is first opened, never on resume; a voided first token doesn't hold the second. `POST /api/admin/study/sessions/{id}/interrupt` is the researcher's way to close an abandoned session (it logs an `interruption` deviation). **Protocol deviations** (`session_deviations`, platform migration `0019`, `pdb.DEVIATION_KINDS` — the session protocol's `personal_information` and `foreknowledge` among them; an optional length in `minutes`, migration `0030`): `POST /api/admin/study/sessions/{id}/deviations` logs one at the time, never edited or deleted; the clock's hard stop logs `timed_out` itself (`logged_by` NULL) and time given back logs its own (below); the roster and the export (`deviations.json`, study-wide and per session) carry them. **Screening covariates** (`ontology_experience`, `prior_llm_use` — coded levels in `pdb.SCREENING_LEVELS` — and `nominated_topic`) are recorded at enrollment and exported beside the code. **The maximum gap** (`study_configs.max_gap_days`, default 21, 0 = none) is a flag, not a gate: `_pair_window` reports `straddled` / `closed` in the roster. Hand-issued tokens (`POST /api/admin/study/tokens`) still work and are never gated. The dashboard (`<AdminEnrolmentPanel>`) is reachable by `researcher` **and** `admin` accounts; researchers see only the Study and Judging tabs.

## Content Access

**Only the owner reads, writes or deletes a dialectic — an admin is a non-owner like any other.** `_authorize_base_access` and `_resolve_session_base` have no staff bypass (until 0.9.5 an admin bypassed both on all 17 dialectic routes, delete included), and both list routes (`GET /api/sessions`, `GET /api/dialectics`) return the caller's own bases and create nothing for anyone else's. The policy is `docs/data-access.md` (public; **bump its policy version when who-can-see-what changes**) and the decision record is `design-notes/content-access-policy.md`. Rules for a new route: content of a dialectic reaches a non-owner only through the planned content-access routes (a POST carrying a reason, a log row, a read-only response — package 2 of the design note), never through the ownership check; **a GET changes no state** (the old admin list opened a session row of the admin's on every base it showed; the one thing a GET may write is its own row in the audit log — see "Audit Log"); **a study session is found by its token** (`pdb.find_session_by_base` selects `study_token IS NOT NULL` — "the newest session on this base" let the admin's row, default `state='active'`, stand in for the participant's and unfroze archived task bases); a study record (`_study_session_for_base`: the task base, or `practice-{id}` owned by that session's participant) takes changes only from its own participant while its session is on it (`_refuse_if_closed(name, actor)`) and is never deleted through the API (`_refuse_study_record_deletion`). Platform migration `0022` removed the session rows held by non-owners; the audit reports any that reappear (`sessions_not_owned`). `tests/test_content_access.py` is the authorization matrix — a new dialectic route goes into its `attempts` list.

**The admin's way in** (`content_access.py`, platform migration `0023`, the Dialectics tab — `<AdminDialecticsTab>`): `GET /api/admin/dialectics` is **metadata only** (name, owner, kind, last activity from `usage`, turns, cost, how often looked at — never content or anything counted from content; it is searched and sorted in the browser, and a search over what people wrote would be reading it; study records are listed by participant code, never the enrollment name, and marked not viewable). Content comes from three **POSTs** — `…/dialectics/view`, `…/report.pdf`, `…/records` (body `base_id` plus either `category` + `reason` or a `grant_id`) — because each writes the log: a reason (`validate_reason`: a key of `CATEGORIES`, a sentence of ≥ `REASON_MIN_CHARS`) opens a **grant** covering that admin and that dialectic for `GRANT_MINUTES`, and every fetch under it is its own `content_access_log` row (`action` grant / view / pdf / records; never updated or deleted; explicit naive UTC). `_admin_content_access` is the one gate: 404 for no base, **409 `study_record` for a study base** (never opened by staff), no reason and no row for the admin's own dialectic, 422 for a bad reason, 403 `grant_expired` for a grant that is lapsed, someone else's, or for another base. The view returns `to_dict()` + conversation and nothing in these routes mutates a base; the admin PDF calls no model (`_ADMIN_PDF_NOTE` stands in for the summary). `GET /api/admin/access-log` and the System tab show the log. **The owner's own records**: `GET /api/dialectics/{name}/records` (and `/api/sessions/{id}/records`) — `content_access.build_records_archive`, the same tar.gz an admin gets under a reason (manifest, state, transcript, turn log, state events, integrity, the per-base dump; the owner appears as `OWNER`), refused for study records. **The one destructive act** (`POST /api/admin/dialectics/delete`, platform migration `0025` widening the log's CHECK to `delete`, policy version 4): `ContentDeleteRequest` carries `category` + `reason` + `confirm_name` and **never a `grant_id`** (a reason to look is not a reason to destroy); the category must be in `content_access.DELETE_CATEGORIES` (views use `VIEW_CATEGORIES`); `confirm_name` must equal `bases.name` exactly (422); every study record is refused (409, `_refuse_study_record_deletion`, development studies included); the admin's own base goes the owner's way (no reason, no row); otherwise `open_grant` → `_delete_base` (the helper `delete_dialectic` also uses) → `record(action='delete')`, logged at WARNING. The viewer's DELETE button shows only for `kind === 'ordinary'`.

**The notice and the research-use choice** (`notice.py` — `NOTICE_VERSION`, `NOTICE_TEXT`, `PROMISES`; platform migration `0026`; policy version 5): **bump `NOTICE_VERSION` on any wording change** — the version is stamped on each acceptance (`actors.terms_version`, `consent_events`) and an outdated one re-shows the notice (`/api/auth/me` → `terms_current`; `<NoticeGate>` in `AuthGate`, after the forced password change; participants are reported current and never gated). `POST /api/auth/signup` refuses without `accept_terms` (422) and records `research_use` (default false); `POST /api/auth/accept-terms` for existing accounts; `PUT /api/auth/research-use` toggles with a `consent_events` row either way. **The research export** (`research_export.py`; admin routes `GET /api/admin/research-exports[/{name}[/pseudonyms]]`, `POST /api/admin/research-export`): only ordinary bases of actors whose `research_use` is on **at export time** (`pdb.research_use_actors` + `pdb.study_session_for_base` to skip study records), owners pseudonymized `U-*`, key in a side file, archives under `{data_dir}/exports/research/` served by name match never path join; each base taken gets a grant + `records` row under `owner_agreed_analysis` so the owner's access notes show it. **Owner-side transparency**: `GET /api/dialectics/{name}/access` (+ session twin) returns `content_access.entries_for_owner` — time, action, admin name, **category only, never the reason sentence**; both list routes carry `looked_at`. A change to any of this is a change to `docs/data-access.md` — bump its policy version.

**Development studies** (platform migration `0024`, `study_configs.development`, policy version 3): a study the team runs on itself to tune the system — its sessions are real participant sessions in every respect (same flow, clock, freeze), but `_admin_content_access` and the list route treat its records as viewable: `_is_development_record(con, session)` resolves the session's token → study config; a grant on one is logged with `base_kind='study_dev'` (`DEVELOPMENT_RECORD_KIND`; the list row carries `study.development` and the log entry `base_kind`). The flag and the allocation seed **exclude each other** (`pdb.set_allocation_seed` raises on a development study; `_check_development_flag` → 422 on a seeded study) and the flag is **fixed once anyone is enrolled or issued a link** (409) — the point is that a real study's records can never become viewable by a later edit. The export manifest carries `development`. A new study-level feature must keep that exclusion: nothing that makes a study registered may be allowed on a development study, and nothing that opens records may be allowed on a study without the flag.

## Audit Log

**The data management plan's promise — logins, exports, views of the identifier key and uploads, logged with user and time — is `audit_log.py`** (platform migration `0028`, table `audit_log`; the System tab's *Audit log* card; `GET /api/admin/audit-log`, admin only; `docs/data-access.md` policy version 6). Not to be confused with `audit.py` / `elenchus audit` / `GET /api/admin/audit`, the platform ↔ filesystem drift check, which the interface calls the *Consistency check*. What writes a row, and where from (`audit_log.ACTIONS`; `GROUPS` is the reader's four kinds):

- `login` — **every session issued.** `pdb.create_auth_session` has exactly two callers, `auth.create_session(actor_id, ttl, *, method=)` and the sign-up transaction in `invites.py`; both call `audit_log.record_login`, and `tests/test_audit_log.py` refuses a third call site that doesn't. `method` is a key of `LOGIN_METHODS` (`password`, `magic_link`, `signup`, `study_link`, `study_link_resume`, `password_change`); the default `direct` is a session made without a sign-in page — a script on the server, or a test.
- `export_made` — written **inside** `study_export.export_study(…, exported_by=)` and `research_export.export_research`, with the archive's size and SHA-256, so no route or script can build one without a row. `exported_by=None` is a run on the server itself.
- `export_downloaded`, `key_downloaded` — the four download routes, through `_audit_download`, **before** the `FileResponse` is built.
- `register_viewed` — the roster route: `display_name` beside `participant_code` *is* the identifier register on screen. `record_once` writes one row per actor × study × `VIEW_WINDOW_MINUTES` (60), because the page refetches the roster after every action; an empty roster writes nothing.
- `upload` — a file put on the server through the application: the provider report, or an interview transcript.
- `transcript_downloaded` (grouped with exports) and `upload_removed` (grouped with uploads) — written inside `interview_transcripts.py`; see "Interview Transcripts".

Rules that must survive any change here: **no row, no file** — `record` raises and its callers let it (a builder removes the archive and key it has just written); **a sign-in is the one exception** — `record_login` never raises (ERROR in the journal, alert `audit_log.write_failed`), or a fault in the log would lock out the admin who has to see it; **rows are never updated or deleted** (a test greps the package for a statement that would); **there is no CHECK on `action`** — the vocabulary is the module's, so a new kind of act needs no table rebuild; `actor_name` / `actor_kind` are copied at the time; `detail` is JSON of figures and file names — never content, never a name from the register; timestamps are explicit naive UTC (`audit_log.now_utc`); the module imports nothing of the platform at load. The log is in every backup and in no export. Writing the row is the one thing a GET may do: it records the read and changes nothing the application acts on. **A new route that hands out an export or a key from codes to names, shows names beside codes, or takes an upload must write its row** (the consent upload to come is `UPLOAD`, as the transcript's is); a new kind of act is a key in `ACTIONS`, a place in `GROUPS`, a branch in `describe`, the table in `docs/administration.md` and the list in `docs/data-access.md`. Views of someone else's dialectic stay in `content_access_log` (they carry a reason); backups in `backup_runs`.

## Session Clock and Session Log

**The session protocol the administrator works from (approved with the ethics application) is the specification for both** — platform migration `0030`; the controls are on each session's row in the Study tab (`<AdminTaskClock>`, `<SessionLogSheet>`), for `researcher` and `admin`.

**`session_clock.py`** — "pause the clock; resume when they are ready; log the length of the pause", and after a failure that cost less than half the session, "continue and extend by the time lost". Table `session_clock_adjustments`: a `pause` row (`started_at_utc`, then `ended_at_utc` + `seconds` at resume; the row with no end is the pause in force, at most one per session) or a `time_lost` row (`seconds`, the cause, `deviation_id`). Routes `POST /api/admin/study/sessions/{id}/clock/pause|resume|give-back`, through `_clock_call`. Rules:

- **Time on the task = the time since the task began − pauses − time given back** (`session_clock.effective_elapsed`). Everything that asks whether the time is up, shows a clock, or stores `study_texts.active_elapsed_seconds` goes through `server._task_clock` — never `pdb.session_state_elapsed_seconds` directly for an `active` session. Pauses are measured with the module's own clock at both ends (naive UTC), the task with the database's at both ends, so the two can be subtracted.
- **The time is never up while paused** (`_time_is_up`). That is what lets an administrator stop the clock on a session a failure has carried past its limit, give the time back and resume — but only before the participant's page has asked `GET /api/study/session`, which ends an overdue task for good.
- **While paused the task takes no turn and cannot be finished** (409 `task_paused` from `_refuse_if_closed`, the positum route and finish). **A text save is deliberately accepted**: the page locks the editor when it learns of the pause, and what was typed before must not be lost.
- **Only staff pause.** There is no participant-side pause: a pause is a break, asked for on the call, not time off the clock to work in. The participant's payload carries `paused` and the totals, never the administrator's notes.
- **The page learns by asking**: `GET /api/study/session/clock` every few seconds during the task (`pollClock` in `index.html`), merged into the session only when a pause begins or ends or time is given back. It is a GET and ends nothing; a state it doesn't expect sends the page to the full session route. `<StudyPausedOverlay>` covers the working screen.
- **Time is given back with its deviation, in one transaction** (`give_back`: `BEGIN … COMMIT` under the caller's lock) — kind `technical_failure` or `interruption`, the cause required, and **the total stays under half the task** (`validate_minutes`; the refusal says to close the session as interrupted instead). There is a clock only in `active`; closing a session as interrupted ends a pause in force.
- Rows are never deleted (a test greps the package); a pause row is updated once, when it ends.

**`session_log.py`** — the protocol's log sheet, "completed by the administrator at the end of every session". `sheet()` reads what the application already has (code, period, sequence letter, condition, topic, opened/closed, the configured model and `models_reported` — the distinct `usage.response_model` of the session's own actor — pauses, time given back, deviations, the minute the text went in, questionnaires done) and `record()` stores the two things it asks of a person: **`consent_confirmed`** (yes or no; there is no default, and a *no* is logged at WARNING) and **`remarks`** (anything the participant said about foreknowledge, distress or the procedure). Table `session_log_entries`: **every submission kept, the newest is the session's log**; each row copies the model identifiers as they stood and the administrator's name. `FORM_VERSION` is stamped on every entry — **bump it when either question's wording changes** (a test pins the pair). Routes `GET`/`POST /api/admin/study/sessions/{id}/log`. The sheet is under the participant's **code**, never the name; the journal line carries the length of the remarks, never their text.

**Both are in the study export** (format `5`): `clock.json` and `session_log.json` per session — the log without `logged_by_name`, ids pseudonymized (`_build_pseudonyms` now also collects whoever logged a deviation, touched a clock or saved a log, so staff who only ran sessions are `R-…`, not `UNMAPPED-…`). `docs/data-access.md` (policy version 8) tells participants what the log holds.

**The questionnaire battery's order is the protocol's too**: `questionnaires.ORDER` = NASA-TLX, EEQ, Trust, SUS; `list_instruments()` follows it and the page walks that list. `INSTRUMENT_VERSION` covers the order as well as the wording (`2` since the reorder), and `tests/test_questionnaires.py` pins both.

Still to build from the same protocol, when asked: the designated model per study with a check and an alert on a mismatch (the sheet shows the identifiers; nothing judges them), the pre-block probe run, and the five comparative items after session 2 "if adopted".

## Interview Transcripts

**Each participant is interviewed once, after session 2; the audio never reaches the server.** The approved plan: recorded on the interviewer's own device, transcribed there, the transcript uploaded through the application, the audio and every local copy deleted within 72 hours. `interview_transcripts.py` (platform migration `0029`, table `interview_transcripts`, the *interview* line under each participant in the Study tab) is the upload and what goes with it. **Admin only, every route** (`GET`/`POST /api/admin/study/{id}/transcripts`, `GET …/{tid}`, `POST …/{tid}/audio-deleted`, `POST …/{tid}/remove`) — the text identifies the person, so a researcher's roster and Study tab say nothing of interviews, and `tests/test_interview_transcripts.py::TestAdministratorsOnly` walks every route for every other role. Rules:

- **Text only.** The page reads the file and posts its text as JSON (`content`); `validate_content` refuses empty, binary (a NUL, or many U+FFFD), over `MAX_CHARS`, or under `MIN_WORDS`, each with a sentence for the person at the screen. Line endings are made uniform and nothing else is touched. **The original file name is never stored or logged** — uploaders name files after people; a download is named `interview-{study}-{code}-{date}.txt`.
- **The deletion is confirmed by a person, on the row.** `audio_deleted` at upload, or `POST …/audio-deleted` later, stores who, when and `STATEMENT_VERSION` — **bump it on any change to `STATEMENT`** (a test pins the pair). `audio_due` is the interview date + 72 hours in whole days; `audio_overdue` is computed at read time and shows red in the Study tab. There is no alert for it (nothing runs on a timer there).
- **One standing transcript per participant.** A second upload is 409 `transcript_exists`; replacing is remove, then upload.
- **Remove wipes the text and keeps the row** (`content = ''`; size, word count and SHA-256 of what was held, `removed_by` / `removed_at_utc` / `removed_reason`). It is the one place a study's material is deleted through the application — for a wrong file, or a participant's request — and the reason stays on the row, **not** in the audit log.
- **Every act is in the audit log, written here, in the same transaction** (`BEGIN … COMMIT` under the caller's platform lock; `_transcript_call` in `server.py` holds it): `upload`, `transcript_downloaded` (before the text is read), `upload_removed`. The log carries the participant's **code**, never the name, the text or the reason. No row, no upload / download / removal.
- **In no export.** `study_export` does not read the table (a test opens the archive and the names key to check); the text is in backups, like everything in the platform database. A new export or bulk download of transcripts must be admin-only and logged per file.
- The list route returns metadata only — **never `content`** — and nothing about allocation.

The withdrawal action to come should call `remove` for the participant's transcript; consent records, when built, are a sibling table with the same shape of rules.

## Self-Serve Operation

The person running a study is an admin with **no shell on the server**, so anything they need day to day must be in the dashboard; when adding a feature, ask whether it leaves them needing SSH. What exists for that: a study's own task length (`study_configs.task_minutes`, platform migration `0015`; NULL = `ELENCHUS_TASK_MINUTES`; read at session time via `_task_minutes(study_id)`, changes logged with the old value); export **downloads** (`GET /api/admin/study/{id}/exports[/{name}]`, researcher; `…/{name}/pseudonyms`, **admin only**, logged at WARNING — a file is served only if `_study_exports(study_id)` lists it, the requested name is never joined into a path); the **System tab** (`GET /api/admin/system`: release, LLM/email configuration without secrets, disk, server time zone, backups — schedule, encryption, the copy off the machine, retention and recent runs, with *Back up now* — the consistency check, the **audit log** (see "Audit Log"), and recent alerts); **stored alerts** (`alerting.DatabaseAlertChannel`, always on beside the console channel, platform migration `0016`, newest `ALERT_HISTORY_ROWS` kept — it must never raise and must work with or without the platform lock held); **email that never fails silently** (every template goes through `email_service.deliver`, which records the last outcome for the System tab and dispatches `email.send_failed` — a category `EmailAlertChannel` refuses to email, or it would loop; `invites.issue_invite_with_outcome` returns `emailed` True / False / None and the Invites tab says so); and `/healthz` `email_enabled`, which the sign-in page uses to say that reset/login links can't be emailed instead of pretending. What still needs the server: upgrades, restores (`elenchus restore`), setting the backup key and copy location, configuring SMTP, the clock. The runbook (`docs/study-runbook.md`) has an admin track and a practice run that needs nobody's help — **`tests/test_practice_run.py` walks that run step by step from a bare admin account, so change the two together**; `docs/judge-guide.md` is what gets sent to the panel — keep its rubric wording in step with `text_judging.py` (bump `RUBRIC_VERSION` there, then update the guide). `docs/robustness-probes.md` is the tester's checklist for the person running the study (browser only, no shell): every *expect* in it is a claim about behaviour, so a change that alters one must update the page.

## Costs

**Tokens are the source of truth; dollars are computed when read.** Every server-side LLM call writes one `usage` row (platform migration `0002`; `purpose` from `0012`) through `opponent._make_usage_recorder(actor_id=, base_id=, purpose=)` — a new LLM call site **must** pass a recorder as `on_result` (or call one), with a `purpose` from `costs.PURPOSES` (`dialectic_turn`, `baseline_turn`, `rolling_summary`, `report_summary`, `study_report`, `sim_persona`); a call without one is spend nobody can see (the two summary calls and the sim personas were exactly that until 0.5). `usage.cost_usd` is the estimate at write time and **nothing reads it**: `costs.priced_groups` fetches usage grouped by day × model × purpose × category × actor × base and prices each group with `pricing.lookup_rate(model, day)`, and every figure — `costs.build_report` (the Costs tab, `GET /api/admin/costs`, `elenchus costs`), and the older `pdb.total_cost` / `daily_cost` / `cost_by_actor` / `usage_for_base` behind `/api/admin/usage` and the integrity report — is a rollup of those groups. `pricing.py` is a *dated* table (`Rate.effective_from`), matched on a normalized name (routing prefix dropped, `.` → `-`) by longest registered prefix; keep keys specific (`claude-opus-4-1`, not `claude-opus-4`) so a future model can't inherit an old sibling's rate, and bump `PRICES_AS_OF` when you check the table. A model with no rate is **unpriced, never free**: `lookup_rate` → None, the report lists it under `unpriced` and leaves its tokens out of every dollar figure. Study sessions are attributed through the token's own actor; calls on `practice-{session_id}` are the tutorial's share; a session is *finished* (its cost final, counted in the per-condition mean used for the projection) from `post_session` on. The budget is JSON under `platform_settings['cost_budget']` (`llm_usd` and/or `infra_usd` over one period; `PUT /api/admin/costs/budget`), display only. Admin-only.

**Infrastructure is recorded, not measured** (`cost_ledger.py`, platform migration `0013`, bottom of the Costs tab): an admin enters hosting / domain / email charges from invoices, because a provider-agnostic ledger survives a change of host or account and needs no billing credential on the box. Three kinds of thing, and **only the first is ever summed**: live `cost_entries` in an infrastructure category (`amount` + `currency` as invoiced, `amount_usd` as charged to the budget; a credit is negative; `estimated` = generated from a recurring item, not yet checked against an invoice); entries in category `llm_provider` — the provider's own figure for a `covers_month`, shown next to the computed LLM spend for reconciliation and **never added to a total** (that money is already counted from tokens); and `cost_recurring` items — a forecast that yields the run-rate, the budget projection (recorded + expected-but-unrecorded + upcoming, via `due_charges`), the unrecorded-month reminder and `record_recurring_month` (idempotent per recurring item × month). Entries are never deleted — `void_entry` keeps the row and excludes it everywhere; `update_entry` logs each field's old → new value, and that server log is the audit trail. Validation and its user-facing messages live in `cost_ledger.validate_*`; the routes take plain dicts and `_ledger_call` maps `ValueError` → 422 `user_message`, `LookupError` → 404. Timestamps are written as explicit naive UTC (`cost_ledger.now_utc`), not `CURRENT_TIMESTAMP`.

**Daily spend alert** (`cost_alerts.py`): the usage recorder calls `cost_alerts.check(con)` after every call that spent tokens (inside the platform lock, wrapped so a failure can never cost a turn). Today's spend is priced from tokens; crossing the threshold dispatches a HIGH alert and each further multiple a CRITICAL one, **each level in its own category** (`cost.daily_spend.x2`) so the dispatcher's (severity, category) dedup window can't swallow 2× because 1× just went out. What has fired today lives in `platform_settings['cost_alert_state']`, so a restart doesn't repeat it; unpriced tokens fire `cost.unpriced_model` once a day, because that spend is invisible to the check. Threshold: `platform_settings['cost_alert']` (`PUT /api/admin/costs/alert`) > `ELENCHUS_DAILY_SPEND_ALERT_USD` > $25; 0 = off. Alerting only — there is deliberately no hard cap.

**Provider reconciliation** (`provider_report.py`, platform migration `0014`): two halves on different machines. *Fetching* (`elenchus-provider-report`, the module's `main`) runs **off the box** with an Admin API key from `ANTHROPIC_ADMIN_KEY` — that key can manage the whole organization and must never reach the server — and calls Anthropic's `GET /v1/organizations/usage_report/messages` (grouped by model + workspace, `bucket_width=1d`, `limit=31`, paginated via `has_more` / `next_page`) and `GET /v1/organizations/cost_report` (grouped by description + workspace; `amount` is **cents as a decimal string**; it has **no API-key filter**, so clean dollars need a workspace of the platform's own). These endpoints are raw HTTP (httpx) — they are not in the Anthropic SDK — and the module must stay importable without pulling in `server` / the registry (a test enforces it). It writes a figures-only JSON file (`FORMAT`). *Importing* (`POST /api/admin/costs/provider-report`) validates the file and **replaces** `provider_usage_daily` rows for the days it covers (derived data, not a ledger), logging each upload in `provider_report_imports`. `reconciliation()` compares provider and platform **over the covered days only**, per model (`canonical_model` strips a trailing release date, never a version), with verdicts `agrees` / `rates_differ` / `provider_saw_more` / `platform_recorded_more`; an imported month wins over a typed-in `llm_provider` figure. The fetcher is tested against a mock transport shaped like the documented responses — it has not been run against the live Admin API.

## Backups

**One pipeline, `backup.run()`, for the button and the schedule** (`POST /api/admin/backup` is `async` and calls it with `run_kind="manual"`; `backup_schedule.loop`, started by the lifespan handler, calls it with `"scheduled"`). It snapshots (`EXPORT DATABASE` of the platform DB and of every base, each base **under its own `handle.lock` and through a cursor**, so a dump never starts inside a turn's transaction and never shares result state with a reader), writes `manifest.json`, tars, **encrypts if `ELENCHUS_BACKUP_KEY` is set** (`backup_crypto.py`: AES-256-GCM in chunks — the STREAM construction — with a per-file scrypt key; the format is in that module's docstring and is versioned by its magic bytes), prunes by age (`ELENCHUS_BACKUP_RETENTION_DAYS`, newest always kept), mirrors every encrypted archive to `ELENCHUS_BACKUP_COPY_DIR` with a SHA-256 read-back, prunes there too, writes one `backup_runs` row (platform migration `0027`; `run_kind`, `outcome` ok / partial / failed, archive **name**, size, sha256, `encrypted`, `copy_outcome`, counts, duration, error) and one INFO line, and raises alerts (`backup.failed`, `.partial`, `.copy_failed`, `.copy_refused`, `.copy_same_disk`). It never raises for a backup that went wrong — only `BackupBusy` when one is already running (the route's 409).

Rules that must survive any change here:

- **A plain archive never leaves the machine.** `sync_copy` copies only `.tar.gz.enc`; a copy directory without a key is `refused_unencrypted` and an alert. A key that is set but too short — or that is the text of a command, `$(openssl …)` pasted into the env file (`secretbox.looks_unexpanded`) — **fails the run**: never a silent fallback to plain, never a key printed in the docs.
- **The copy directory is never created**, so an unmounted share fails instead of filling the local disk; the next run that can copies everything that is missing.
- **Nothing in an archive's layout comes from a base's name.** Dumps go under the base's own file path (`_dump_plan`: `bases/{owner}/{stem}/`) and the manifest maps them back; until 0.15.0 the directory was the name as typed, and a dialectic called `../../x` or `/tmp/x` made the backup write there. `restore.py` treats a manifest as untrusted input (`_safe_rel`) and a tar as untrusted (`_extract`).
- **Every dump goes through `duckdb_dump.export_database`.** DuckDB writes views alphabetically, `base_sequents` reads `current_assessments`, and so a per-base dump as DuckDB writes it **cannot be imported**; `make_loadable` reorders `schema.sql`. The study export's `base/` dump uses it too; a new `EXPORT DATABASE` call site must as well. `restore.py` repairs older dumps as it loads them.
- **The scheduler decides from `backup_runs`, not from a timer** (`backup_schedule.is_due`: the day's slot is settled by a scheduled run that didn't fail; a failure is retried hourly, three times at most; a manual backup doesn't settle it). No test runs the lifespan, so the loop is tested through `tick` and a driven `loop`.
- **`restore.py` and `duckdb_dump.py` import neither `server` nor the registry** (a test enforces it): they are what runs on a fresh machine. `elenchus restore` never writes into a directory that isn't empty, and removes what it made if it could not finish.
- Timestamps are explicit naive UTC (`backup.now_utc`); archive names carry UTC.

`tests/test_restore.py` is the round trip (real data → encrypted backup → restore → opened with `DBRegistry`); run it and `tests/test_duckdb_dump.py` under the box's DuckDB version before a release that touches any of this. What the application does not manage: the tarballs a deploy makes by hand (`pre-<ver>-…tar.gz`), which are plain copies of the whole data directory.

## Settings

LLM settings (model, API key, base URL/endpoint, protocol) are configured at runtime by an **admin** via the gear-icon settings modal or `PUT /api/settings` (both gated by `require_admin`). They are **persisted server-side** in `platform_settings`: model/base_url/protocol in plaintext, the API key Fernet-encrypted via `secretbox.py` using the `ELENCHUS_SECRET_KEY` master key. At startup (`_apply_persisted_llm_settings` in the lifespan handler) persisted values are loaded and override the env-derived config (precedence: persisted > env). If `ELENCHUS_SECRET_KEY` is unset, a UI-set key is applied live but not persisted (lost on restart); `GET /api/settings` reports `persistence_available` / `key_persisted` and never returns the key value. An env file is not a shell script: a master key written as `$(openssl rand -base64 36)` is those characters, so the lifespan's `_check_master_key` logs an ERROR and raises `secret_key.unexpanded` (it does not refuse the key — that would lose the stored LLM key and stop every session). Deploy recipes must generate keys with a command of their own, never inside a quoted heredoc.

## Adding a Migration

Numbered SQL files under `src/elenchus/migrations/{platform,base}/`. Each must begin with `-- version: N`. The runner applies any version strictly greater than the current `meta.schema_version`, each in its own transaction. Forward-only — restore from backup to roll back. Use `ALTER TABLE ... ADD COLUMN ... DEFAULT ...` for backwards-compatible additions; the default backfills existing rows — and **put the DEFAULT column last among the file's statements on that table**: on DuckDB 1.5 a non-string DEFAULT followed by another ALTER on the same table in one transaction fails at commit on a populated table (never on an empty one, so only the deploy rehearsal catches it; `tests/test_migrations.py::TestMigrationHygiene` refuses the pattern statically). After adding a migration, update any positional `INSERT INTO table VALUES (...)` to be column-explicit (otherwise the now-mismatched value count will break the route). Tests in `tests/test_migrations.py` lock in the schema's shape per version.
