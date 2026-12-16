# Installing Elenchus on a server without root

For a Linux machine that somebody else runs: an institution's IT service
gives you an ordinary account, keeps the system updated, and puts its own web
server in front. You cannot install system packages, write to `/opt` or
`/etc`, or change the web server.

This is the counterpart of the [Operations Runbook](../docs/OPERATIONS.md),
which covers a machine you administer yourself and explains each setting.
This page says what differs, and what to do, in order.

> **Tested** on Alma Linux 10 with Python 3.12 and SELinux enforcing, on ARM
> and Intel, in December 2026. Other distributions with systemd should need
> only small changes.

The names below are made up. Replace `study.example.org` with your machine's
address and `/mnt/backup` with the storage you were given. Keep your own
filled-in copy of this page private: names, accounts and schedules of a
machine that somebody else runs are theirs to publish.

## What to ask the people who run the machine

| Ask for | Because |
|---|---|
| A service account of its own, with *lingering* on | The service must start with the machine, not with your login. |
| Python 3.11 or newer | The application needs it. |
| Outbound HTTPS to the model provider, and to PyPI for installing | Nothing works without the first. |
| Their web server to pass requests to `127.0.0.1:8080`, with the `Host` and `X-Forwarded-Proto` headers | Links in mail are built from the address people use. |
| **A wait of 120 seconds for a reply** (`proxy_read_timeout` in nginx) | A model call may take 90. See [the web server](#5-the-web-server). |
| A mail relay, and the sender address you may use | Invitations and password resets go by mail. Without it, links are passed on by hand. |
| Storage on a different system, mounted on the machine | For the backup copies. |
| How long their web server's request logs are kept, and who can read them | They hold the network address of everyone who opens the site, and when. |
| How often the machine is snapshotted, and how long snapshots are kept | It decides how soon erased data is really gone. |
| When the machine restarts for updates | No session may be running then. |

Ask for a second, smaller machine as well if you can: for trying an upgrade
first, and for the restore test. **Real data is never restored onto it.**

## How the work is done

Every step runs as the service account. If you reach it with `sudo su -`, two
things are missing from the shell, so start every one with:

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)   # without it, "systemctl --user" cannot reach the service manager
APP=$HOME/elenchus
```

**Getting a file to the service account.** A file you copy to `/tmp` may
arrive readable by your own account only, and the service account then gets
*Permission denied*. Copy it and open it up in one command, from your own
computer:

```bash
ssh YOU@study.example.org 'cat > /tmp/FILE && chmod 644 /tmp/FILE' < FILE
```

Never put a secret there: everyone on the machine can read it.

## 0. Look before touching

```bash
id -un; echo "$HOME"
head -3 /etc/os-release; uname -m; python3 --version
nproc; free -h | head -2; df -h "$HOME" /mnt/backup
timedatectl | grep -E "zone|synchron"     # "System clock synchronized: yes"
loginctl show-user "$USER" -p Linger      # Linger=yes
systemctl --user is-system-running        # running
ss -ltn | grep -E ':8080 |:25 '           # 8080 free; 25 listening, if there is a mail relay
touch /mnt/backup/.w && rm /mnt/backup/.w && echo "storage writable"
```

Settle lingering and the storage before going on. Until the application is
installed, the machine's address shows the web server's *502 Bad Gateway*.
That is as it should be: the web server is there, and nothing is behind it
yet.

## 1. The environment

Everything lives in the account's home: the program, its data, its log and
its settings.

```bash
install -d -m 700 "$APP" "$APP/data" "$APP/logs" "$APP/releases" "$APP/bin"
python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install -q --upgrade pip
```

## 2. The application

Install the released version, checked against the hash PyPI lists, with **the
library versions you tested**, not whatever is newest today. The list is a
tested machine's `pip freeze` without its `elenchus` line, saved as
`$APP/constraints.txt`. On a first installation there is none: leave out
`-c "$APP/constraints.txt"`, and make the list from the result.

```bash
V=X.Y.Z                       # the release
SHA=…                         # the sha256 PyPI lists for elenchus-$V-py3-none-any.whl
"$APP/venv/bin/pip" download -q --no-deps --dest "$APP/releases" "elenchus==$V"
echo "$SHA  $APP/releases/elenchus-$V-py3-none-any.whl" | sha256sum -c -
"$APP/venv/bin/pip" install -q -c "$APP/constraints.txt" "$APP/releases/elenchus-$V-py3-none-any.whl"
"$APP/venv/bin/pip" check
"$APP/venv/bin/pip" freeze | grep -v '^elenchus' | diff - "$APP/constraints.txt" | grep '^<' \
  || echo "every library as on the list"
```

Never pipe `pip` through `tail` or `head`: a failed install then looks like a
quiet one.

## 3. The settings file

`~/.config/elenchus/elenchus.env`, readable by the service account only. It
is **not a shell script**: a value is taken as written, so a key must be the
output of a command, never the command itself.

```bash
install -d -m 700 "$HOME/.config/elenchus"
ENVF=$HOME/.config/elenchus/elenchus.env
( umask 077
  printf '%s\n' \
    "ELENCHUS_DATA=$APP/data" \
    "PORT=8080" \
    "ELENCHUS_HOST=127.0.0.1" \
    "SESSION_COOKIE_SECURE=true" \
    "ELENCHUS_LOG_LEVEL=INFO" \
    "ELENCHUS_PUBLIC_URL=https://study.example.org" \
    "ELENCHUS_BACKUP_COPY_DIR=/mnt/backup/elenchus" \
    "EMAIL_BACKEND=smtp" \
    "SMTP_HOST=localhost" \
    "SMTP_PORT=25" \
    "SMTP_USE_TLS=false" \
    "SMTP_FROM=noreply@study.example.org" > "$ENVF"
  # The master key that protects the stored model key: made here, by a
  # command of its own, never printed or copied anywhere.
  echo "ELENCHUS_SECRET_KEY=$(openssl rand -base64 36)" >> "$ENVF" )
grep -Eq '=(\$\(|`)' "$ENVF" && echo "STOP: a value is a command" || echo "keys ok"
cut -d= -f1 "$ENVF"                       # names only
```

- **No mail relay?** Leave out the `EMAIL_BACKEND` and `SMTP_*` lines. The
  Invites tab then gives each link to pass on by hand.
- **Two machines on one storage** each need a copy directory of their own.
- **The model's API key does not go in this file.** An administrator enters
  it in the Settings window, and it is stored encrypted under the master key.
- **The backup key** is added by the person who holds it
  ([backups](#7-backups-and-the-restore-test)).

## 4. The first administrator, then the service

The first administrator is made **before** the service starts, because only
one process at a time may open the database. It asks for a password:

```bash
ELENCHUS_DATA="$APP/data" "$APP/venv/bin/elenchus" admin create --email you@example.org --name "Your name"
```

The service is a **user unit**, `~/.config/systemd/user/elenchus.service`:

```ini
[Unit]
Description=Elenchus study server

[Service]
Type=simple
EnvironmentFile=%h/.config/elenchus/elenchus.env
Environment=TZ=UTC
ExecStart=%h/elenchus/venv/bin/elenchus
Restart=on-failure
RestartSec=5
TimeoutStopSec=30
KillSignal=SIGTERM
UMask=0077
NoNewPrivileges=true
StandardOutput=append:%h/elenchus/logs/elenchus.log
StandardError=inherit

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now elenchus
curl -s http://127.0.0.1:8080/healthz     # {"status":"ok", ...}
ss -ltn | grep ':8080 '                   # 127.0.0.1:8080 only
grep -E "WARNING|ERROR|CRITICAL" "$APP/logs/elenchus.log" || echo "no warnings"
```

Errors about `ELENCHUS_BACKUP_KEY` are expected until it is set. **Set it
next, before any real data is entered:** the first scheduled backup runs as
soon as the service starts, and without a key it is plain. (A plain archive
stays on the machine and is never copied off it.)

How the unit differs from the Runbook's, and why:

- **No `User=`.** It runs as the account that owns it.
- **No `ProtectSystem` / `ProtectHome` / `ReadWritePaths`.** In a user unit
  these need user namespaces, and they change how file ownership looks on
  mounted storage. Here the account itself is the boundary.
- **The log goes to a file of its own**, not the system journal, whose
  retention is not yours to set.
- **`WantedBy=default.target`**, with lingering on, starts the service when
  the machine starts.

## 5. The web server

The setting that matters is **how long it waits for a reply**. nginx and
Apache wait 60 seconds unless told otherwise. A model call may take up to 90
before the application gives up and says so.

nginx counts the time between two pieces of a reply, so a reply that arrives
bit by bit could take longer in all. That does not help here: the application
sends nothing until the model has finished, so the whole call is one silence,
and it must fit.

With the default wait, the web server gives up first. The same turn, behind
nginx waiting 60 seconds, with a stand-in for the model's provider that was
overloaded twice and then took 58 seconds:

| Limits (a request / a whole call) | What the person saw | What happened to the turn |
|---|---|---|
| as shipped, 60 s / 90 s | nginx's bare *504 Gateway Time-out* page, after 60 s | **applied afterwards**, behind the error |
| 30 s / 50 s | the application's own message after 50 s: *The AI took too long to respond…* | not applied |
| 30 s / 50 s, with a reply that takes 25 s | the reply, after 25 s | applied |

So either the web server waits 120 seconds, or the settings file gets two more
lines:

```text
ELENCHUS_LLM_REQUEST_SECONDS=30
ELENCHUS_LLM_CALL_SECONDS=50
```

If nginx's configuration is readable, this shows its wait. Look again after
any change made to it:

```bash
grep -rhsE '^[[:space:]]*proxy_read_timeout' /etc/nginx     # nothing = 60 seconds
```

nginx also refuses a request body over 1 MB by default. An hour's interview
transcript is far below that.

**Its request log.** The code in a personal link is never part of the address
the web server sees (it stands behind a `#`, and the page sends it in a header,
`X-Elenchus-Code`), so the usual request log holds none. Ask that request
headers are not logged for this site. Releases up to 0.30.1 put the codes in
the address: there, have the log switched off or kept briefly.

## 6. Checks before anyone else signs in

1. `https://study.example.org/healthz` answers from **outside** the
   institution's network, for example from a phone off its wifi.
2. Sign in. The Settings window opens with the gear on the **home page**: set
   the model and the API key. In the dashboard's System tab, the *Address*
   row is green, the *AI model* row shows the limits you expect, and the only
   alerts are those about the backup key, until it is set.
3. **One real reply**, in a practice dialogue of your own. Nothing else
   proves that the model can be reached from this machine.
4. An invitation to an address of your own arrives. Look in the spam folder
   too.
5. The System tab's *Consistency check* lists nothing.

## 7. Backups and the restore test

The application backs itself up every day at 09:00 UTC, and a few minutes
after each study session; the Runbook says how.

- **The copy directory.** Make it once. The application never creates it, so
  that storage which is not mounted makes the copy fail instead of filling
  the local disk:

  ```bash
  install -d -m 700 /mnt/backup/elenchus
  ```

- **The key** is made and set by the person who holds it, straight after the
  install, in a terminal that nobody else is reading, an AI assistant
  included:

  ```bash
  ( umask 077; echo "ELENCHUS_BACKUP_KEY=$(openssl rand -base64 36)" >> ~/.config/elenchus/elenchus.env )
  grep '^ELENCHUS_BACKUP_KEY=' ~/.config/elenchus/elenchus.env | cut -d= -f2-   # into the password manager
  systemctl --user restart elenchus
  ```

  They keep it in a password manager that takes entries which are not for a
  website, and a second copy somewhere else: without the key no backup can be
  opened. Then *Back up now* in the System tab. The archive must show as
  encrypted and copied.

- **Missing storage.** The backup is still made on the machine, the copy
  fails with *"does not exist (is the storage mounted?)"* and an alert, and
  the next backup after the storage returns copies everything that is
  missing.

- **The restore test, timed, before the first real enrolment**, on the second
  machine or with made-up data only. Use the key **as it was saved**, which is
  half of what this tests. Write it to a file with `umask 077`, and delete the
  file afterwards:

  ```bash
  A=/mnt/backup/elenchus/elenchus-YYYYmmdd-HHMMSS.tar.gz.enc
  "$APP/venv/bin/elenchus" restore "$A" --verify-only --key-file KEYFILE
  "$APP/venv/bin/elenchus" restore "$A" --into "$HOME/restore-test" --key-file KEYFILE
  ```

  Then run from it, without touching the live settings. A second settings
  file, read after the first, wins:

  ```bash
  D=$HOME/.config/systemd/user/elenchus.service.d
  install -d -m 700 "$D"
  printf '%s\n' "ELENCHUS_DATA=$HOME/restore-test" "ELENCHUS_BACKUP_AT=off" > "$HOME/.config/elenchus/restore-test.env"
  printf '%s\n' "[Service]" "EnvironmentFile=%h/.config/elenchus/restore-test.env" > "$D/restore-test.conf"
  systemctl --user daemon-reload && systemctl --user restart elenchus
  ```

  Sign in at the machine's address, open a dialectic, and write down the date
  and the time it took. Then go back to the live data:

  ```bash
  rm "$HOME/.config/systemd/user/elenchus.service.d/restore-test.conf" "$HOME/.config/elenchus/restore-test.env"
  systemctl --user daemon-reload && systemctl --user restart elenchus
  rm -r "$HOME/restore-test"
  ```

- **Snapshots are copies too.** An erased participant's data is gone only
  when the last backup *and* the last snapshot that held it are gone. Add the
  longest of those times to the day of the erasure, and compare it with what
  participants were promised.

## 8. The log is part of the record

The log records every model call, alert, settings change and request, and the
analysis needs it after the study. Once a month, close it, compress it, and
copy it **encrypted** to the storage, because it holds the email addresses of
staff and judges.

`~/elenchus/bin/keep-log.sh`, mode 700:

```bash
#!/bin/bash
set -euo pipefail
umask 077
D=$HOME/elenchus/logs
LOG=$D/elenchus.log
COPY=${ELENCHUS_BACKUP_COPY_DIR:-}
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
date -u +"-- %Y-%m-%d %H:%M UTC"
if [ -s "$LOG" ]; then
  cp -p "$LOG" "$D/elenchus-$STAMP.log" && : > "$LOG"
  gzip -9 "$D/elenchus-$STAMP.log"
  echo "kept elenchus-$STAMP.log.gz"
fi
if [ -z "${ELENCHUS_BACKUP_KEY:-}" ]; then echo "not copied: no backup key"; exit 1; fi
if [ ! -d "$COPY" ]; then echo "not copied: the backup storage is not there"; exit 1; fi
install -d -m 700 "$COPY/logs"
# Every kept log that has no copy yet, so that a month the storage missed is made good.
for f in "$D"/elenchus-*.log.gz; do
  [ -e "$f" ] || continue
  out=$COPY/logs/$(basename "$f").enc
  [ -e "$out" ] && continue
  openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass env:ELENCHUS_BACKUP_KEY -in "$f" -out "$out.part"
  mv "$out.part" "$out"
  echo "copied $(basename "$out")"
done
```

`~/.config/systemd/user/elenchus-keep-log.service`:

```ini
[Unit]
Description=Keep the Elenchus log: monthly, compressed, encrypted copy to the backup storage

[Service]
Type=oneshot
EnvironmentFile=%h/.config/elenchus/elenchus.env
ExecStart=%h/elenchus/bin/keep-log.sh
StandardOutput=append:%h/elenchus/logs/keep-log.log
StandardError=inherit
```

`~/.config/systemd/user/elenchus-keep-log.timer`:

```ini
[Unit]
Description=Keep the Elenchus log, on the first of each month

[Timer]
OnCalendar=*-*-01 04:00:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now elenchus-keep-log.timer
systemctl --user list-timers elenchus-keep-log.timer
systemctl --user start elenchus-keep-log.service     # one run now
tail -3 "$APP/logs/keep-log.log"                     # "kept …", "copied …"
```

Each run writes what it did to `keep-log.log`, because an account without root
may not be able to read the system journal, and a failed copy would go
unseen. If the storage was missing one month, the next run makes that copy too.

A copy opens with the backup key:

```bash
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass file:KEYFILE -in elenchus-….log.gz.enc | gunzip
```

The service goes on writing to the emptied log without a restart, because the
file is opened for appending.

## 9. Upgrades and restarts

Upgrade only between allocation blocks, never while a session is open, and
only after the study's administrators have been told. Try it on the second
machine first.

1. *Back up now* in the System tab; check the archive was copied.
2. With `V` and `SHA` for the new release, and its library list in
   `$APP/constraints.txt`:

   ```bash
   "$APP/venv/bin/pip" download -q --no-deps --dest "$APP/releases" "elenchus==$V"
   echo "$SHA  $APP/releases/elenchus-$V-py3-none-any.whl" | sha256sum -c -
   OLD=$(systemctl --user show elenchus -p MainPID --value)
   systemctl --user stop elenchus
   "$APP/venv/bin/pip" install -q -c "$APP/constraints.txt" "$APP/releases/elenchus-$V-py3-none-any.whl"
   "$APP/venv/bin/pip" check
   systemctl --user start elenchus
   curl -s http://127.0.0.1:8080/healthz                                   # the new version
   echo "process: $OLD -> $(systemctl --user show elenchus -p MainPID --value)"
   grep -E "Prompt elenchus|ERROR|CRITICAL" "$APP/logs/elenchus.log" | tail -3
   ```

3. One real reply.

**When the machine restarts for updates**, the service comes back through
lingering, the log timer catches up, and the next backup copies what is
missing. But a session under way is cut off, so plan none across the
machine's update window, and work out that hour in each participant's time
zone. A move to another Python version needs the environment made again (§1
and §2).
