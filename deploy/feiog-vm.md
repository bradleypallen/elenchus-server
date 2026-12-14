# Installing Elenchus on the FEIOG virtual machines (Alma Linux 10)

The study's data management plan names a virtual machine run by FEIOG, the
University of Amsterdam's Faculty of Science ICT service, as the only home
of the study's data. This guide installs the application there. It is the
counterpart of the [Operations Runbook](../docs/OPERATIONS.md), which
explains each setting. This page says what to do, in order, on these
machines.

> **Status:** written from FEIOG's answers of 14 December 2026 and from a
> trial installation on Alma Linux 10.3. The trial machine was set up the
> way FEIOG describes theirs: the `podman` account without root, nginx in
> front with its default 60-second wait, a mail relay on `localhost:25`, and
> separate storage on `/backup`. Every step below ran on it. What the trial
> could not cover is listed in §11.

## The machines

| Machine | For | Reachable from |
|---|---|---|
| `ivi-elenchus.science.uva.nl` | the study | outside UvA on port 443, once the faculty's security and privacy evaluation has approved it |
| `ivi-elenchus-dev.science.uva.nl` | trials, and the restore test before the study begins | UvA networks only |

**What FEIOG runs, and we do not touch:**

- Alma Linux 10, with Python 3.12, updated continuously. The machine
  restarts on Monday nights at about 02:00 Amsterdam time, in practice
  every week.
- nginx in front, which holds the certificate and passes requests to
  `localhost:8080` with the `Host` and `X-Forwarded-Proto` headers. It
  waits **60 seconds** for a reply (§5).
- A mail relay on `localhost:25`, sending as `noreply-<machine>-science@uva.nl`.
- Faculty storage mounted on `/backup`, for the backup copies. It is a
  different system from the machine.
- SSH from UvA networks, the UvA VPN included. **There is no root.** You log
  in with your own account and switch to the service account with `sudo su - podman`.
  `sudo` asks for your password at that step.

**How the work is done.** Every step below runs as `podman`, in a shell
opened by the person who administers the machine. That person answers the
`sudo` prompt themselves. Start every such shell with:

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)   # without it, "systemctl --user" cannot reach the service manager
APP=$HOME/elenchus
```

(After `su -`, the trial's shell had neither variable set, and
`systemctl --user` failed until it was set.)

**The rules for real data.** From the first real enrolment:

- Nothing but the study runs on `ivi-elenchus`.
- No plain copy of its data is made. The safety copy before an upgrade is
  an encrypted backup (§9), never a `tar` of the data directory, or a
  withdrawn participant's data would outlive the 30 days the study
  promises.
- Real data is never restored onto `ivi-elenchus-dev`, because the plan
  names one machine.
- FEIOG keeps snapshots of the machine for 30 days (as of December 2026)
  and does not delete them on request. So **an erasure is carried out on
  the day it is asked for**: the last snapshot that holds the data is then
  gone about 30 days later.

## 0. Look before touching

```bash
id -un; echo "$HOME"                      # podman, and its home
head -3 /etc/os-release; uname -m         # Alma Linux 10.x; x86_64
python3 --version                         # Python 3.12.x
nproc; free -h | head -2; df -h "$HOME" /backup
timedatectl | grep -E "zone|synchron"     # "System clock synchronized: yes"
loginctl show-user "$USER" -p Linger      # Linger=yes, or the service does not come back after a restart
systemctl --user is-system-running        # running
ss -ltn | grep -E ':8080 |:25 '           # 8080 free; 25 listening (the mail relay)
touch /backup/.w && rm /backup/.w && echo "storage writable"
```

If `Linger` is `no`, or `/backup` is not writable, ask FEIOG before going
on.

## 1. The environment

Everything lives in the account's home: the program, its data, its log and
its settings. There is nothing under `/opt` or `/etc`.

```bash
install -d -m 700 "$APP" "$APP/data" "$APP/logs" "$APP/releases" "$APP/bin"
python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install -q --upgrade pip
```

## 2. The application, with the libraries the beta ran

Install the released version with **the same library versions as the tested
machine**, not whatever is newest today. The list is the beta machine's
`pip freeze` without its `elenchus` line. Copy it to `/tmp` and make it
readable by everyone (`chmod 644`), because `podman` cannot read your own
home directory. Then:

```bash
cp /tmp/constraints.txt "$APP/constraints.txt"
V=X.Y.Z                       # the release
SHA=…                         # the sha256 PyPI lists for elenchus-$V-py3-none-any.whl
"$APP/venv/bin/pip" download -q --no-deps --dest "$APP/releases" "elenchus==$V"
echo "$SHA  $APP/releases/elenchus-$V-py3-none-any.whl" | sha256sum -c -
"$APP/venv/bin/pip" install -q -c "$APP/constraints.txt" "$APP/releases/elenchus-$V-py3-none-any.whl"
"$APP/venv/bin/pip" check
"$APP/venv/bin/pip" freeze | grep -v '^elenchus' | diff - "$APP/constraints.txt" | grep '^<' \
  || echo "every library as on the list"
```

The last command prints any library installed at a different version from
the list. It must print nothing but "every library as on the list". The
list itself may have lines the installation does not. On the AWS machine,
`distro` and `tqdm` were left behind by an older library and nothing uses
them. Never pipe `pip` through `tail` or `head`: a failed install then
looks like a quiet one.

## 3. The settings file

`~/.config/elenchus/elenchus.env`, readable by `podman` only. It is **not a
shell script**: a value is taken as written, so a key must be the output of
a command, never the command itself.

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
    "ELENCHUS_PUBLIC_URL=https://ivi-elenchus.science.uva.nl" \
    "ELENCHUS_LLM_REQUEST_SECONDS=30" \
    "ELENCHUS_LLM_CALL_SECONDS=50" \
    "ELENCHUS_BACKUP_COPY_DIR=/backup/elenchus" \
    "EMAIL_BACKEND=smtp" \
    "SMTP_HOST=localhost" \
    "SMTP_PORT=25" \
    "SMTP_USE_TLS=false" \
    "SMTP_FROM=noreply-ivi-elenchus-science@uva.nl" > "$ENVF"
  # The master key that protects the stored model key: made here, by a
  # command of its own, never printed or copied anywhere.
  echo "ELENCHUS_SECRET_KEY=$(openssl rand -base64 36)" >> "$ENVF" )
grep -Eq '=(\$\(|`)' "$ENVF" && echo "STOP: a value is a command" || echo "keys ok"
cut -d= -f1 "$ENVF"                       # names only
```

- **On `ivi-elenchus-dev`:** use `ELENCHUS_PUBLIC_URL=https://ivi-elenchus-dev.science.uva.nl`,
  `SMTP_FROM=noreply-ivi-elenchus-dev-science@uva.nl` and
  `ELENCHUS_BACKUP_COPY_DIR=/backup/elenchus-dev`. The storage is mounted
  on both machines, so each one copies to a directory of its own.
- **The sender address** follows FEIOG's pattern. Check it against their
  message, and against the first invitation's *From* line (§6).
- **The two limits** are there because of nginx's 60-second wait (§5). If
  FEIOG raises the wait to 120 seconds, remove both lines and restart.
- **The model's API key does not go in this file.** An administrator
  enters it in the Settings window after the first sign-in, and it is
  stored encrypted under the master key.
- **The backup key** is added later, by the person who holds it (§7).

## 4. The first administrator, then the service

The first administrator is made **before** the service starts, because only
one process at a time may open the database. It asks for a password, which
the administrator types:

```bash
ELENCHUS_DATA="$APP/data" "$APP/venv/bin/elenchus" admin create --email you@uva.nl --name "Your name"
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

How it differs from the Runbook's system unit, and why:

- **No `User=`.** It runs as the account that owns it.
- **No `ProtectSystem` / `ProtectHome` / `ReadWritePaths`.** In a user unit
  these need user namespaces, and they change how file ownership looks on
  the storage. Here the account itself is the boundary.
- **The log goes to a file of its own** (§8), not the system journal,
  whose retention FEIOG sets.
- **`WantedBy=default.target`**, with lingering on: the service starts when
  the machine does, whether or not anyone is logged in. On the trial it was
  answering 4 seconds after boot.

Under SELinux enforcing, the trial saw no denials.

## 5. Their web server

FEIOG's nginx does what the application needs, with one exception: **it
waits 60 seconds for a reply.** A model call may take up to 90 seconds
before the application gives up and says so, so as shipped the web server
gives up first. The trial ran the same turn both ways, against a stand-in
for the model's provider. The stand-in was overloaded twice and then took
58 seconds to answer:

| Limits (a request / a whole call) | What the person saw | What happened to the turn |
|---|---|---|
| as shipped, 60 s / 90 s | nginx's bare *504 Gateway Time-out* page, after 60 s | **applied afterwards**, behind the error |
| `ELENCHUS_LLM_REQUEST_SECONDS=30`, `ELENCHUS_LLM_CALL_SECONDS=50` | the application's own message after 50 s: *The AI took too long to respond…* | not applied |
| 30 s / 50 s, with a reply that takes 25 s | the reply, after 25 s | applied |

So the settings file carries the two limits (§3). The longest reply the
AWS machine has recorded took 21 seconds. The System tab's *AI model* row
shows the limits in force.

The rest checks out:

- **`Host` and `X-Forwarded-Proto` are passed on.** With
  `ELENCHUS_PUBLIC_URL` set as well, mailed links begin with the public
  address either way. The System tab's *Address* row must be green.
- **Uploads:** nginx refuses a request body over 1 MB by default. An
  hour's interview transcript is far below that. Ask FEIOG if a larger
  upload is ever needed.

## 6. Checks before anyone else signs in

1. `https://ivi-elenchus.science.uva.nl/healthz` answers from **outside**
   UvA, from a phone off the university's wifi. (Only once the port is
   open.)
2. Sign in. In the Settings window, set the model and the API key. In the
   System tab: *Address* is green, the release and libraries are as
   expected, the *AI model* row shows 30 s / 50 s, and there are no alerts.
3. **One real reply.** A practice dialogue of your own, one turn, or
   *Check now* on a study's model card. Nothing else proves the model can
   be reached from this machine. Then delete the practice dialogue.
4. An invitation to an address of your own arrives, from the sender in §3.
   Look in the spam folder too.
5. The System tab's *Consistency check* lists nothing.

## 7. Backups and the restore test

The application backs itself up every day at 09:00 UTC; the Runbook's §7
says how. On these machines:

- **The copy directory.** Make it once. The application never creates it,
  so that storage which is not mounted makes the copy fail instead of
  filling the local disk:

  ```bash
  install -d -m 700 /backup/elenchus
  ```

- **The key** is made and set by the person who holds it, in a terminal of
  their own that nobody else is reading. They keep a copy off the machine:

  ```bash
  ( umask 077; echo "ELENCHUS_BACKUP_KEY=$(openssl rand -base64 36)" >> ~/.config/elenchus/elenchus.env )
  grep '^ELENCHUS_BACKUP_KEY=' ~/.config/elenchus/elenchus.env | cut -d= -f2-   # into the password manager
  systemctl --user restart elenchus
  ```

  Then *Back up now* in the System tab. The archive must show as encrypted
  and copied. Without a key, archives are plain and are never copied.

- **Missing storage.** If `/backup` is missing (for example after a restart),
  the backup is still made on the machine. The copy fails with *"/backup/elenchus does not exist
  (is the storage mounted?)"* and an alert. The next backup after the storage
  returns copies everything that is missing. The trial did exactly this.

- **The restore test, timed**, on `ivi-elenchus-dev`, **before the first
  real enrolment**. It needs one archive from `/backup/elenchus` and the
  key, written to a file with `umask 077` and deleted afterwards:

  ```bash
  A=/backup/elenchus/elenchus-YYYYmmdd-HHMMSS.tar.gz.enc
  "$APP/venv/bin/elenchus" restore "$A" --verify-only --key-file KEYFILE
  "$APP/venv/bin/elenchus" restore "$A" --into "$HOME/restore-test" --key-file KEYFILE
  ```

  Then do what a rebuild would do. Stop the service
  (`systemctl --user stop elenchus`), point `ELENCHUS_DATA` in the settings
  file at `$HOME/restore-test`, and start it again. Sign in at the
  machine's address, open a dialectic, and write down the date and the
  minutes it took. Afterwards, point `ELENCHUS_DATA` back. On the trial,
  from the archive to a second instance answering with the same account
  and dialectic took 3 seconds. A model key stored on the other machine is
  encrypted under that machine's master key, so on this one it is entered
  again in the Settings window.

- The storage keeps its own snapshots (hourly, the last 7 days). With the
  application's 14 days of archives, an erased participant's data is gone
  from the storage within 21 days.

## 8. The log is part of the record

The log records every model call, alert, settings change and request. The
analysis needs it after the study. It is written to
`~/elenchus/logs/elenchus.log`. Once a month it is closed, compressed, kept
on the machine, and copied **encrypted** to the storage, because it holds
the email addresses of staff and judges and the web addresses people
opened.

`~/elenchus/bin/keep-log.sh`, mode 700:

```bash
#!/bin/bash
set -euo pipefail
umask 077
D=$HOME/elenchus/logs
LOG=$D/elenchus.log
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
[ -s "$LOG" ] || { echo "nothing to keep"; exit 0; }
cp -p "$LOG" "$D/elenchus-$STAMP.log" && : > "$LOG"
gzip -9 "$D/elenchus-$STAMP.log"
if [ -z "${ELENCHUS_BACKUP_KEY:-}" ]; then echo "not copied: no backup key" >&2; exit 1; fi
if [ ! -d /backup/elenchus ]; then echo "not copied: the backup storage is not there" >&2; exit 1; fi
install -d -m 700 /backup/elenchus/logs
openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass env:ELENCHUS_BACKUP_KEY \
  -in "$D/elenchus-$STAMP.log.gz" -out "/backup/elenchus/logs/elenchus-$STAMP.log.gz.enc"
echo "kept elenchus-$STAMP.log.gz and copied it, encrypted, to the backup storage"
```

`~/.config/systemd/user/elenchus-keep-log.service`:

```ini
[Unit]
Description=Keep the Elenchus log: monthly, compressed, encrypted copy to the backup storage

[Service]
Type=oneshot
EnvironmentFile=%h/.config/elenchus/elenchus.env
ExecStart=%h/elenchus/bin/keep-log.sh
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
```

A copy opens with the backup key:

```bash
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass file:KEYFILE -in elenchus-….log.gz.enc | gunzip
```

On the trial, the copy opened with the key. The service went on writing to
the emptied log without a restart, because the file is opened for
appending.

## 9. Upgrades

Upgrades happen only between allocation blocks, never while a session is
open, never on a Monday night, and only after the study's administrators
have been told.

1. *Back up now* in the System tab; check the archive was copied.
2. In a `podman` shell (see the start of this page), with `V` and `SHA` for
   the new release and the new release's constraints list in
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

3. One real reply (§6, step 3).

The trial upgraded from 0.29.0 to 0.30.0 this way. Each upgrade needs the
administrator at the keyboard for the `sudo` prompt. There is no
unattended route on these machines.

## 10. Monday nights

The machine installs updates whenever they come, and restarts on Monday
nights at about 02:00 Amsterdam time when an update needs it, which in
practice is every week. Everything above comes back by itself:

- the service, through lingering;
- the log timer, which catches up if it missed the first of the month;
- the copy to the storage, at the next backup if the storage was late.

**No session may still be running at 02:00 Amsterdam time on a Monday
night.** In winter that is 20:00 in New York and 17:00 in California.
Between 14 and 28 March 2027, when only the US has moved its clocks, it is
21:00 and 18:00.

Python 3.12 patch updates need nothing done. A move to another Python
version would need the environment made again (§1–2).

## 11. What the trial did not cover

- **An Intel processor.** The trial ran on ARM. Every library is published
  for both; `ivi-elenchus-dev` is the check.
- **FEIOG's own configuration:** their nginx beyond its defaults, the kind
  of storage behind `/backup` and how its ownership looks from `podman`,
  their login, and their firewall.
- **Mail delivery.** The trial's relay held the message, from the right
  sender and with a link beginning at the public address, but nothing left
  the machine.
- **A real model call** from the UvA network.

Each is checked on the machines themselves, in §0, §6 and §7.
