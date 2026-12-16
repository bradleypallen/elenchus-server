# Operations Runbook

This document covers deploying and operating an Elenchus server in
production — the configuration the Sloan Foundation-funded study pilot
(grant G-2026-79650) runs on. It
assumes a single small Linux VM (2 vCPU / 4 GB RAM is ample for ≤24
participants) with a public hostname and TLS.

> For a **managed cloud deployment** (AWS or Google Cloud) that wraps
> this on-instance core in managed TLS, backups, secrets, monitoring,
> and IaC — see [`cloud-deployment.md`](cloud-deployment.md). It reuses
> the systemd unit, `backup.py`, `/healthz`, and the pre-pilot checklist
> below.

> **DuckDB is single-writer-per-file.** Elenchus runs as **one**
> server process. Do not run multiple workers (`uvicorn --workers N`)
> or multiple containers against the same data directory — they will
> corrupt each other. Vertical scale only; horizontal scale means
> migrating the platform DB to Postgres (the `db/registry.py`
> boundary is shaped for that swap).

## 1. Install

```bash
# As a dedicated unprivileged user, e.g. `elenchus`, living under /opt.
sudo useradd --system --create-home --home-dir /opt/elenchus --shell /usr/sbin/nologin elenchus
sudo -u elenchus python3 -m venv /opt/elenchus/venv     # Python 3.11 or newer
sudo -u elenchus env HOME=/opt/elenchus /opt/elenchus/venv/bin/pip install --upgrade pip
sudo -u elenchus env HOME=/opt/elenchus /opt/elenchus/venv/bin/pip install elenchus
```

**Install the versions you tested.** `pip install elenchus` takes the
newest version of every library the project allows, which on a new machine
is not what an older machine runs. For a study, write down what the tested
machine has (`pip freeze`) and install with it as a constraints file
(`pip install -c constraints.txt elenchus==X.Y.Z`), so that the new
machine runs the same libraries.

Three libraries are held to one major version by the project itself,
because a new major of any of them is a change to plan, not to pick up: the
Anthropic library (it decides the API version every request carries), the
OpenAI library (used only with an OpenAI-compatible provider, but loaded at
every start whichever provider is configured) and DuckDB (it reads and
writes every record; see "DuckDB" in §7). The startup log and the System
tab say which of each an instance runs. Upgrading Elenchus with `pip`
moves an instance to the majors the release is made for; an install that
leaves the libraries alone (`pip install --no-deps`) does not, and
`pip check` then names the one that is out of range.

**A real reply is the only proof.** After installing or upgrading, send
one turn (or press *Check now* on a study's model card) before anyone
depends on it. One known trap: the provider libraries read compressed
replies with the `brotli` package whenever one is installed, and need
1.2.0 or later. A fresh environment has none and is fine; an older copy
left in a shared environment makes every reply fail as a "connection
error". The server reports that case at startup.

**Not under `/home`.** The unit in §4 runs with `ProtectHome=true`, which
hides `/home` from the service, so a program installed there cannot be
started (`status=203/EXEC`); with SELinux enforcing (RHEL, Alma, Rocky)
systemd may not run a program from a home directory at all. `/opt` works
on both. On those systems the default `python3` is too old: install
`python3.12` and make the environment with it.

The data directory (`$ELENCHUS_DATA`, default `./dialectics`) holds
everything stateful: `platform.duckdb`, `bases/{actor_id}/*.duckdb`,
`backups/`, and `exports/`. Put it on persistent, backed-up storage.

```bash
sudo install -d -o elenchus -g elenchus -m 750 /var/lib/elenchus
```

## 2. Environment

Create `/etc/elenchus/elenchus.env` (root-owned, mode 0640, group
`elenchus`) — never commit secrets to the repo. **This file is not a shell
script**: systemd reads each value as written, so a key must be the
*output* of `openssl rand -base64 36`, pasted in — a line such as
`ELENCHUS_SECRET_KEY=$(openssl rand -base64 36)` makes those 26 characters
the key. The server refuses a backup key of that shape, and for the master
key logs an ERROR at startup and raises an alert:

```ini
# ── Required ──
ELENCHUS_API_KEY=sk-ant-...          # or ANTHROPIC_API_KEY
ELENCHUS_DATA=/var/lib/elenchus
PORT=8741

# ── Recommended in production ──
ELENCHUS_MODEL=claude-opus-4-6
SESSION_COOKIE_SECURE=true           # required behind HTTPS
# Listen only on this machine, so that the reverse proxy (§5) is the
# only way in. Without it the plain-HTTP port answers on every network
# interface and a firewall has to cover it.
ELENCHUS_HOST=127.0.0.1
# The address people use. Needed only when the proxy does not pass on
# the visitor's Host and X-Forwarded-Proto (§5): links in invitations,
# login links and password resets then begin with this.
# ELENCHUS_PUBLIC_URL=https://elenchus.your-institution.edu
BCRYPT_ROUNDS=12                     # production default; never lower
# Master key for encrypting the admin-set LLM API key at rest. Set once
# (e.g. `openssl rand -base64 36`); lets an admin set/rotate the key from
# the UI and have it survive restarts. Keep it stable — changing it makes
# the stored key undecryptable.
ELENCHUS_SECRET_KEY=...

# ── Sloan Foundation-funded study: leave Phase B OFF ──
# (omit ELENCHUS_ENABLE_PHASE_B entirely — default is off)

# ── Alerting (Phase C) ──
ALERT_EMAIL_TO=ops@your-institution.edu
ALERT_EMAIL_MIN_SEVERITY=high
EMAIL_BACKEND=smtp
SMTP_HOST=smtp.your-institution.edu
SMTP_PORT=587
SMTP_USER=elenchus@your-institution.edu
SMTP_PASSWORD=...
SMTP_FROM=elenchus@your-institution.edu

# ── Cost tracking (optional: add or correct a model's rate; costs are
#    priced from recorded tokens when read, so this fixes history too) ──
# ELENCHUS_PRICING_JSON={"my-model":{"input_per_1m":1.0,"output_per_1m":2.0}}

# ── Sampling temperature: only for an OpenAI-compatible provider.
#    Anthropic's API takes none (nothing is sent; the provider's
#    default, 1.0, applies), and a different value set here is
#    reported at startup as an error, never used ──
# ELENCHUS_TEMPERATURE=0.7

# ── How long a model call may take, in seconds: one request to the
#    provider (60), and a whole call with its retries and waits (90).
#    The second must stay below what the reverse proxy waits (§5: 120);
#    behind a proxy that waits 60 seconds, set e.g. 30 and 50 ──
# ELENCHUS_LLM_REQUEST_SECONDS=60
# ELENCHUS_LLM_CALL_SECONDS=90

# ── Logging: INFO records every LLM call, alert, ledger and study-setting
#    change in the journal (the audit trail); WARNING only problems ──
# ELENCHUS_LOG_LEVEL=INFO

# ── Memory (optional): open dialectic files kept at once (~10 MB each)
#    and how long an unused one stays open. A 1 GB host is fine with
#    the defaults; raise the first on a bigger one if the log says the
#    bound is exceeded under normal load ──
# ELENCHUS_MAX_OPEN_BASES=32
# ELENCHUS_BASE_IDLE_SECONDS=900

# ── Backups (§7): the server makes one a day on its own ──
# The key encrypts every archive. Generate it once (`openssl rand -base64
# 36`) and KEEP A COPY OFF THE SERVER: it is what opens the copies.
ELENCHUS_BACKUP_KEY=...
# Storage separate from this machine that encrypted archives are copied to.
# ELENCHUS_BACKUP_COPY_DIR=/mnt/backup-share/elenchus
# ELENCHUS_BACKUP_AT=09:00             # daily, UTC; `off` = no schedule
# ELENCHUS_BACKUP_RETENTION_DAYS=14
```

### Email via Amazon SES (the AWS path)

`EMAIL_BACKEND=smtp` works with any relay; on AWS, SES is the natural one.
Setup (region must match `SMTP_HOST`):

1. **Verify the sending domain.** `aws sesv2 create-email-identity
   --email-identity <domain>` (Easy DKIM), then add the three returned
   `<token>._domainkey.<domain> CNAME <token>.dkim.amazonses.com` records
   (plus a `_dmarc` TXT) to DNS. SES flips to verified within minutes.
2. **Create SMTP credentials** in the SES console (*SMTP settings → Create
   SMTP credentials*). This makes an IAM user behind the scenes and shows
   the SMTP username/password **once** — put them in `SMTP_USER` /
   `SMTP_PASSWORD`.
3. **Env:** `SMTP_HOST=email-smtp.<region>.amazonaws.com`, `SMTP_PORT=587`,
   `SMTP_USE_TLS=true`, `SMTP_FROM=no-reply@<domain>` (any address at the
   verified domain).
4. **Sandbox:** new SES accounts can only send to *verified* recipient
   addresses and are capped (~200/day). Verify your test recipients, or
   request production access (console, ~24 h) —
   [`deploy/ses-production-access.md`](https://github.com/bradleypallen/elenchus-server/blob/main/deploy/ses-production-access.md)
   has the request ready to paste and what to put in place first. Until
   then the dashboard tells an admin when a message was refused; links
   have to be passed on by hand.

## 3. Bootstrap the first admin

One-time, before first launch:

```bash
sudo -u elenchus env $(grep -v '^#' /etc/elenchus/elenchus.env | xargs) \
  /opt/elenchus/venv/bin/elenchus admin create \
  --email admin@local --name "Study Admin"
```

(Or set `ELENCHUS_ADMIN_PASSWORD` in the env file for a non-interactive
create.) Migrating from a pre-0.2 single-user install? Run
`elenchus migrate-legacy --create-admin` once.

## 4. systemd unit

`/etc/systemd/system/elenchus.service`:

```ini
[Unit]
Description=Elenchus dialectical knowledge base server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=elenchus
Group=elenchus
EnvironmentFile=/etc/elenchus/elenchus.env
# Run in UTC. DuckDB fills plain TIMESTAMP columns (opened_at, closed_at,
# submitted_at, …) in the process's *local* zone, so a server in UTC makes
# every stored time unambiguous. (What participants are told — e.g. when a
# second session opens — is computed as a true instant and is right in any
# zone; the capture log's `at_utc` fields are always UTC; and the study
# export records this setting as `server_timezone`.)
Environment=TZ=UTC
ExecStart=/opt/elenchus/venv/bin/elenchus
Restart=on-failure
RestartSec=5

# Graceful shutdown: the FastAPI lifespan handler closes every DuckDB
# connection (flushing WALs) on SIGTERM. Give it room.
TimeoutStopSec=30
KillSignal=SIGTERM

# Raise the file-descriptor limit — each open base costs ≥1 fd; the
# registry warns below 256.
LimitNOFILE=4096

# Hardening.
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
# Everything else is read-only to the service. If backups are copied off
# the machine (§7), add that directory here too — without it every copy
# fails and the System tab shows `backup.copy_failed` — and put a `-` in
# front of it: a directory named plainly must exist when the service
# starts, so storage that is not attached at that moment would keep the
# whole application from starting (`status=226/NAMESPACE`). With the `-`
# the application starts, backs up locally, and copies what is missing
# as soon as the storage is back:
#   ReadWritePaths=/var/lib/elenchus -/mnt/backup-share/elenchus
ReadWritePaths=/var/lib/elenchus
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now elenchus
sudo systemctl status elenchus
journalctl -u elenchus -f         # live logs
```

## 5. Nginx (TLS termination + reverse proxy)

Elenchus serves plain HTTP; terminate TLS at Nginx. With
`SESSION_COOKIE_SECURE=true`, cookies are only sent over HTTPS, so the
proxy **must** set `X-Forwarded-Proto`.

`/etc/nginx/sites-available/elenchus`:

```nginx
server {
    listen 443 ssl http2;
    server_name elenchus.your-institution.edu;

    ssl_certificate     /etc/letsencrypt/live/elenchus.your-institution.edu/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/elenchus.your-institution.edu/privkey.pem;

    # LLM turns can take 30 s; don't let the proxy time them out.
    proxy_read_timeout 120s;
    client_max_body_size 5m;

    location / {
        proxy_pass http://127.0.0.1:8741;
        proxy_set_header Host              $host;
        proxy_set_header X-Real-IP         $remote_addr;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}

server {
    listen 80;
    server_name elenchus.your-institution.edu;
    return 301 https://$host$request_uri;
}
```

The `Host` and `X-Forwarded-Proto` lines also decide what the links the
server writes into mail begin with (an invitation, a login link, a
password reset): the server trusts them from a proxy on the same machine
and builds the link from them. **If you do not configure the proxy
yourself** — a web server managed by your institution — check the System
tab's *Address* row after the first sign-in: it shows what a mailed link
would begin with, in red when that is not the address in your browser.
If it is wrong, set `ELENCHUS_PUBLIC_URL` (§2) and restart. A proxy on
*another* machine must also be named in uvicorn's `FORWARDED_ALLOW_IPS`,
and the application must then listen on an address that proxy can reach.

**What `proxy_read_timeout` decides.** When the proxy stops waiting, the
application does not: the request goes on, and if the model's reply then
arrives the turn is recorded — the person saw an error and finds the reply
on the next reload. So the application must always have answered first,
and it does, as long as the proxy waits longer than a model call may
take: one request to the provider is given up after 60 seconds, and a
whole call — at most four requests, at most 30 seconds of waiting between
them — after 90 (`ELENCHUS_LLM_REQUEST_SECONDS`,
`ELENCHUS_LLM_CALL_SECONDS`, §2; the System tab's *AI model* row shows
both). The person then sees the application's own message and can send
again. **If you do not configure the proxy yourself**, find out how long
it waits — nginx's own default is 60 seconds — and set the two limits
below it. The numbers are from use: the longest of the first hundred
calls took 21 seconds, and the longest reply the application ever asks
for, at the slowest speed seen, 55.

```bash
sudo ln -s /etc/nginx/sites-available/elenchus /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
# TLS cert (one-time): sudo certbot --nginx -d elenchus.your-institution.edu
```

## 6. Health monitoring

`GET /healthz` is unauthenticated and cheap (one platform-DB read; no
per-base files touched). It returns `200 {"status":"ok",...}` when
healthy and `503 {"status":"degraded",...}` when the platform DB is
unreachable or the data dir isn't writable. Point your uptime monitor
at it:

```bash
curl -sf https://elenchus.your-institution.edu/healthz | jq
# {"status":"ok","schema_version":7,"phase_b_enabled":false,
#  "llm_configured":true,"checks":{"platform_db":"ok","data_dir":"ok"}}
```

The response also surfaces two config sanity flags worth alerting on:
`phase_b_enabled` (must be `false` for the Sloan Foundation-funded study) and
`llm_configured` (must be `true`, or every dialogue turn will fail).

## 7. Backups

The server backs itself up. A task inside the server process — the only
process that can read its own DuckDB files — makes a backup every day at
`ELENCHUS_BACKUP_AT` (HH:MM UTC, default `09:00`; `off` = no schedule),
and catches up after a restart if the server was down at that time. It
also makes one **after each study session**: about four minutes after the
text is handed in (what the step stores is then there), and again for the
questionnaires, at least ten minutes apart. `off` turns these off too. The
admin's **BACK UP NOW** button (System tab; `POST /api/admin/backup`)
runs the same pipeline on demand. No cron job and no stored admin
password are needed; `scripts/backup.py` still works for an extra backup
triggered from outside.

Each run:

1. writes `$ELENCHUS_DATA/backups/elenchus-YYYYmmdd-HHMMSS.tar.gz` (the
   time is UTC): a DuckDB `EXPORT DATABASE` dump of the platform DB and
   of every dialectic, with a `manifest.json` saying which is which;
2. **encrypts it** when `ELENCHUS_BACKUP_KEY` is set — the file becomes
   `….tar.gz.enc` (AES-256-GCM in authenticated chunks, key derived with
   scrypt; the format is written out in `backup_crypto.py`) and the plain
   archive is removed;
3. **deletes archives older than** `ELENCHUS_BACKUP_RETENTION_DAYS`
   (default 14; `0` = never);
4. **copies every encrypted archive that isn't there yet to**
   `ELENCHUS_BACKUP_COPY_DIR` — storage separate from the machine, such as
   a mounted share — checks each copy by SHA-256, and applies the same
   retention there;
5. records the run in `backup_runs`, writes one line to the log, and
   raises an alert if anything failed.

```ini
# /etc/elenchus/elenchus.env
ELENCHUS_BACKUP_KEY=...                  # openssl rand -base64 36 — and keep a copy OFF the server
ELENCHUS_BACKUP_COPY_DIR=/mnt/backup-share/elenchus
# ELENCHUS_BACKUP_AT=09:00               # UTC
# ELENCHUS_BACKUP_RETENTION_DAYS=14
```

Three rules are built in:

- **An unencrypted archive never leaves the machine.** With a copy
  directory and no key, nothing is copied and an alert says so.
- **The copy directory is never created.** If the share isn't mounted the
  copy fails — and is made at the next run that can — rather than filling
  the local disk under the mount point. The System tab also says when
  the "copy" is on the same filesystem as the data.
- **The newest archive in each place is never deleted**, so a schedule
  that has stopped can't remove the last backup.

The service has to be allowed to write to the copy directory: it must be
owned by (or writable for) the service user, and with the unit of §4 it
must be named in `ReadWritePaths` — with a `-` in front, as the unit's
comment explains — because that unit makes the rest of the file system
read-only to the service.

**The key.** `ELENCHUS_BACKUP_KEY` is a different secret from
`ELENCHUS_SECRET_KEY`. Keep a copy of it somewhere that is not the server
(a password manager): if the machine is lost, the copies on the share
cannot be read without it. A key shorter than 20 characters is refused,
and backups then fail loudly rather than being written unencrypted.

The System tab's BACKUPS card shows all of this to an admin: the
schedule and the next run, whether backups are encrypted, whether and
where they are copied, the retention period, and the last few runs.

What the application does not prune: tarballs you make yourself around
an upgrade. They are whole, unencrypted copies of the data directory —
delete them once the upgrade has settled, or they outlive the retention
period you have promised.

### Restore

```bash
# Does this key open this archive, and does everything in it load? Writes nothing.
ELENCHUS_BACKUP_KEY=... elenchus restore ARCHIVE --verify-only

# Rebuild a data directory — a new, empty one; never over live data.
elenchus restore ARCHIVE --into /var/lib/elenchus.restored --key-file backup.key
```

`elenchus restore` runs offline, on any machine with Elenchus installed.
It decrypts the archive if it is encrypted, loads every dump into DuckDB
files laid out as the server expects, and prints what it restored and how
long each phase took (also written to `restore-report.json` in the new
directory). To put the result into service: stop the server, move the old
data directory aside, move the restored one into its place with the
service user as owner, start the server, and check `/healthz` and
`elenchus audit`. Restoring is also the rollback path for an upgrade —
migrations are forward-only.

**What was done after the backup has to be done again**, and first of all
an erasure or a withdrawal: an older backup still holds that person's data.
Compare the restored protocol log and audit log with what you know happened
since. If the old server may come back to life, make sure its service stays
off, so that two copies aren't collecting data at once. Uploads, consents
and ratings made since the backup are asked for again.

**Do the drill before the first participant, with the key taken from
where you keep it, not from the server.** It is the only test that the
key you hold is the key the backups were made with. Time it: the report
has the figures.

An archive can be opened without Elenchus too: decrypt it (the format is
in `backup_crypto.py`), untar it, and `IMPORT DATABASE 'dir'` each dump;
`manifest.json` says which file each one was. Archives made before 0.15.0
have no manifest, and their per-dialectic dumps list a view before the
view it reads, so a plain `IMPORT DATABASE` of one fails — `elenchus
restore` repairs the order as it goes.

### DuckDB

Elenchus is held to **one major version of DuckDB** — 2.x since release
0.26.0 (`pip` will not choose another). The reason is what a database
file is: **one created under a newer major cannot be opened by an older
one**, while files that already existed stay readable by both. (Measured
between 2.0.1 and 1.5.6.) A new major is therefore moved to on purpose,
in a release of its own, never picked up by a fresh install.

**Upgrading from a release before 0.26.0** (DuckDB 1.x) installs DuckDB 2
with it. What to know:

- **Back up first** — *Back up now* on the System tab, and keep the copy
  of the data directory you make before any upgrade.
- The files open as before and keep their format. A dialectic created
  after the upgrade is stored in DuckDB 2's format.
- **Going back to the earlier release** is therefore not just
  reinstalling it: the earlier release cannot open what was created
  since. Either put back the copy of the data directory from before the
  upgrade (nothing created since is in it), or take a backup under the
  new release and `elenchus restore ARCHIVE --into NEW_DIR` under the old
  one — a backup is a dump, not a copy of the files, and loads under
  either. Both directions have been run.
- An open dialectic takes somewhat more memory under DuckDB 2 (about 6 MB
  against 4 MB); `ELENCHUS_MAX_OPEN_BASES` is sized for 10 MB each.

The requirement stops an installer, not a person: `pip install -U duckdb`
prints a warning and goes ahead, and an upgrade made with `--no-deps`
leaves the old DuckDB in place. The server therefore checks at startup,
and a DuckDB of another major is an ERROR in the journal, a critical
alert (`duckdb.major_not_supported`) and a red line in the System tab's
*Release* row. If you see it:

- **An older DuckDB than the release is made for:** stop the server,
  `pip install 'duckdb>=2,<3'`, start it. The data opens under either.
- **A newer one**, and nothing has been created since it was installed
  (no new dialectic, no session opened): stop the server, install the
  DuckDB the release asks for, start it.
- **A newer one, and something has been created**, or you cannot tell:
  keep the server on the DuckDB it has, press *Back up now*, and then,
  with the server stopped, install the DuckDB the release asks for and
  `elenchus restore ARCHIVE --into NEW_DIR`; put the restored directory
  in place of the data directory as described under "Restore".

## 8. Per-study data export

At the end of a study, a researcher runs the export from the
dashboard (Study tab → EXPORT) or via the API:

```bash
curl -sf -b cookies.txt -X POST \
  https://elenchus.your-institution.edu/api/admin/study/PILOT/export
```

This writes `$ELENCHUS_DATA/exports/study-PILOT-*.tar.gz` (the
analysis-ready archive with pseudonymized IDs) plus a
`*.pseudonyms.json` mapping file **next to** the archive. The mapping
file links opaque IDs back to real participants — keep it with your
participant-tracking records and **exclude it from any public
deposit** (Zenodo, OSF). The tar itself carries no emails or names.

## 9. Log rotation

systemd-journald already rotates `journalctl` output. The cron-side
backup log needs its own rotation — `/etc/logrotate.d/elenchus`:

```
/var/log/elenchus/*.log {
    weekly
    rotate 12
    compress
    missingok
    notifempty
    create 0640 elenchus elenchus
}
```

```bash
sudo mkdir -p /var/log/elenchus && sudo chown elenchus:elenchus /var/log/elenchus
```

## 10. Operational checklist (Sloan Foundation-funded study pilot)

Before the first participant session:

- [ ] `elenchus sim` (scripted) passes, run as the service user with the
      service's own settings (it works in a temporary directory of its
      own and leaves the live data alone) — the full study flow runs green
      end-to-end through every role, **including the access/auth probe
      phase** (tenant isolation, privilege gating, single-use tokens,
      session revocation, judge-view blinding). Then `elenchus sim
      --driver llm` against the production model as a dress rehearsal:
      confirm real participants/judges complete, check the cost + p95
      latency the report prints, and sanity-check that judge
      condition-guess accuracy is near chance (the blinding holds).
- [ ] `RUN_UI_E2E=1 pytest tests/e2e/` passes — the real frontend
      renders and routes in a browser (login, signup-from-invite,
      participant study link, blinded judge view, graceful auth errors).
      Requires `pip install -e ".[e2e]"` + `python -m playwright install
      chromium`. See `tests/e2e/README.md`.
- [ ] `GET /healthz` returns 200 with `llm_configured:true` and
      `phase_b_enabled:false`.
- [ ] Admin can log in; a test participant token consumes cleanly and
      walks briefing → tutorial → active.
- [ ] `EMAIL_BACKEND=smtp` and a test invite email actually arrives
      (the alerting + invite paths share the SMTP backend).
- [ ] `ALERT_EMAIL_TO` set; trigger a simulated failure (e.g. revoke
      the API key for one turn) and confirm an alert email lands.
- [ ] Backup cron has run once and produced a readable archive.
- [ ] TLS valid; `SESSION_COOKIE_SECURE=true`; cookies flow.
- [ ] The System tab's *Address* row is green (a mailed link begins with
      the address people use) and says the application answers only on
      the server itself.
- [ ] The System tab's *Release* row names a DuckDB 2.x and shows no red
      line under it.
- [ ] EEQ questionnaire wording reviewed and signed off (the eight
      items in `questionnaires.py` ship as a draft). Review packet with
      per-item construct/concern analysis + a decision sheet:
      [`docs/eeq-review.md`](eeq-review.md). Any reword → bump
      `INSTRUMENT_VERSION`.
