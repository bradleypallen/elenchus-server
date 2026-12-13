# Installing Elenchus on a FEIOG virtual machine (Alma Linux)

The study's data management plan names a virtual machine run by FEIOG, the
University of Amsterdam's Faculty of Science ICT service, as the only home
of the study's data. This is the installation guide for that machine. It is
the Alma Linux counterpart of the [Operations Runbook](../docs/OPERATIONS.md),
which explains each setting; this page says what to do, in order, on this
kind of machine.

> **Status: draft.** Written from a trial installation on Alma Linux 9.9
> (2 processors, 4 GB, SELinux enforcing, Apache in front) that ran every
> step below. Places marked **[FEIOG]** wait for the faculty's answers
> about their machine; each says what to do either way.

**What FEIOG provides, and what we do not touch.** Alma Linux, updated
automatically on Monday nights, sometimes with a restart; their own web
server in front, which holds the certificate and passes requests on to
`localhost:8080`; login with a UvA account. We install the application as a
system service behind that web server. We do not run our own web server,
certificate tool or container.

**The rule for real data.** From the first real enrolment, nothing but the
study runs on this machine, and no plain copy of its data stays on it: the
safety copy before an upgrade is an encrypted backup (§8), never a `tar` of
the data directory, or a withdrawn participant's data would outlive the
30 days the study promises.

## 0. Look before touching

```bash
cat /etc/os-release | head -3         # Alma Linux 9.x
uname -m                               # x86_64 [FEIOG]: the trial ran on ARM
nproc; free -h; df -h / /var           # 2 processors and 4 GB are ample
timedatectl | grep -E "zone|synchron"  # "System clock synchronized: yes"
getenforce                             # Enforcing is fine
sudo ss -ltnp                          # what already listens; 8080 must be free
dnf list --installed 'python3.12*' 2>/dev/null; dnf info python3.12 | head -3
```

[FEIOG] Find out how their web server reaches the application (port 8080 on
this machine, as their pages say) and how long it waits for a reply (§5).

## 1. Python and the service user

```bash
sudo dnf install -y python3.12 openssl     # from Alma's own AppStream repository
sudo useradd --system --create-home --home-dir /opt/elenchus \
     --shell /sbin/nologin elenchus
sudo -u elenchus python3.12 -m venv /opt/elenchus/venv
sudo -u elenchus env HOME=/opt/elenchus /opt/elenchus/venv/bin/pip install --upgrade pip
sudo install -d -o elenchus -g elenchus -m 750 /var/lib/elenchus
```

Under `/opt`, never `/home`: the service runs with `ProtectHome=true`, and
SELinux will not let systemd start a program from a home directory.

## 2. The application, at the version the beta ran

Install the released version and **the same library versions the tested
machine runs**, not whatever is newest today. Take the list from the beta
machine (on AWS, under the same user):

```bash
# On the beta machine:
sudo -u elenchus /opt/elenchus/venv/bin/pip freeze | grep -v '^elenchus' > constraints.txt
```

Copy `constraints.txt` to this machine **into `/tmp`, readable by everyone**
(`chmod 644`): the `elenchus` user cannot read your home directory. Then:

```bash
V=X.Y.Z    # the release the beta's fixes went into
sudo -u elenchus env HOME=/opt/elenchus /opt/elenchus/venv/bin/pip download \
     --no-deps --dest /tmp/elenchus-$V "elenchus==$V"
sha256sum /tmp/elenchus-$V/*.whl     # must equal the sha256 PyPI lists for that file
sudo -u elenchus env HOME=/opt/elenchus /opt/elenchus/venv/bin/pip install \
     -c /tmp/constraints.txt /tmp/elenchus-$V/elenchus-$V-py3-none-any.whl
sudo -u elenchus env HOME=/opt/elenchus /opt/elenchus/venv/bin/pip check
sudo -u elenchus /opt/elenchus/venv/bin/pip freeze | diff - /tmp/constraints.txt
```

The last line should show only the `elenchus` line. Never pipe `pip` through
`tail` or `head`: a failed install then looks like a quiet one.

## 3. The settings file

`/etc/elenchus/elenchus.env`, owned by root, group `elenchus`, mode 640.
This file is **not a shell script**: a value is taken as written, so a key
must be the *output* of a command, never the command.

```bash
sudo install -d -m 755 /etc/elenchus
sudo tee /etc/elenchus/elenchus.env > /dev/null <<'ENV'
ELENCHUS_DATA=/var/lib/elenchus
PORT=8080
ELENCHUS_HOST=127.0.0.1
SESSION_COOKIE_SECURE=true
ELENCHUS_LOG_LEVEL=INFO
ENV
# The master key that protects the stored model key: generated here, by a
# command of its own, and never printed or copied anywhere.
echo "ELENCHUS_SECRET_KEY=$(openssl rand -base64 36)" | sudo tee -a /etc/elenchus/elenchus.env > /dev/null
sudo chgrp elenchus /etc/elenchus/elenchus.env && sudo chmod 640 /etc/elenchus/elenchus.env
# No value may be the text of a command. This must print "keys ok":
sudo grep -Eq '=(\$\(|`)' /etc/elenchus/elenchus.env && echo "STOP: a value is a command" || echo "keys ok"
sudo cut -d= -f1 /etc/elenchus/elenchus.env       # names only
```

Lines to add as FEIOG answers:

| Setting | When | Value |
|---|---|---|
| `ELENCHUS_PUBLIC_URL` | [FEIOG] if their web server does not pass on the visitor's address (Apache's default does not) | `https://` and the address participants use |
| `ELENCHUS_BACKUP_COPY_DIR` | [FEIOG] once UvA storage separate from the machine is attached (§7) | a directory on that storage, e.g. `/mnt/elenchus-backup/elenchus` |
| `ELENCHUS_LLM_REQUEST_SECONDS`, `ELENCHUS_LLM_CALL_SECONDS` | [FEIOG] only if their web server waits less than 120 seconds (§5) | below what it waits |
| `EMAIL_BACKEND=smtp`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | [FEIOG] if UvA's mail server relays for us | as they give them |
| `ELENCHUS_BACKUP_KEY` | set by the person who holds the backup key, themselves (§7) | the output of `openssl rand -base64 36` |

The model's API key is **not** put in this file: an administrator enters it
in the Settings window after the first sign-in, and it is stored encrypted
under the master key.

## 4. The first administrator, then the service

The first administrator is made **before** the service starts (one process
at a time may open the database), in your own terminal, because it asks
for a password:

```bash
sudo -u elenchus env HOME=/opt/elenchus ELENCHUS_DATA=/var/lib/elenchus \
     /opt/elenchus/venv/bin/elenchus admin create --email you@example.org --name "Your name"
```

`/etc/systemd/system/elenchus.service` — the Runbook's unit (§4 there), as
it ran on the trial:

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
Environment=TZ=UTC
ExecStart=/opt/elenchus/venv/bin/elenchus
Restart=on-failure
RestartSec=5
TimeoutStopSec=30
KillSignal=SIGTERM
LimitNOFILE=4096
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
# The backup storage (§7) is named here with a leading "-": storage that is
# not attached when the machine starts then does not stop the application.
ReadWritePaths=/var/lib/elenchus -/mnt/elenchus-backup/elenchus
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now elenchus
curl -s http://127.0.0.1:8080/healthz     # {"status":"ok", ... "llm_configured":false ...}
sudo ss -ltnp | grep 8080                 # 127.0.0.1:8080 only
sudo journalctl -u elenchus -o cat --since "-5 min" | grep -E "ERROR|CRITICAL|WARNING"
```

Under SELinux enforcing the trial saw no denials for the application. If
one appears: `sudo ausearch -m avc -ts recent`.

## 5. Their web server

What it must do, whoever runs it:

- **Pass requests to `http://127.0.0.1:8080/`**, over HTTPS only. Under
  SELinux an Apache on this machine needs `setsebool -P
  httpd_can_network_connect 1` to do so; theirs may already have it.
- **Wait long enough.** A model call may take up to 90 seconds before the
  application gives up and says so; the web server must wait longer, or the
  person sees an error while their turn is still being made — and is then
  applied behind it. [FEIOG] If it waits 120 seconds or more, nothing is
  set. If it waits less (60 seconds is Apache's and nginx's default), set
  the two limits below its figure in the settings file, for example
  `ELENCHUS_LLM_REQUEST_SECONDS=30` and `ELENCHUS_LLM_CALL_SECONDS=50`
  behind a 60-second wait (the Runbook's §5 gives the figures they come
  from). The System tab's *AI model* row shows the
  limits in force.
- **Accept uploads of a few megabytes** (an interview transcript, a consent
  form, a provider report).
- **Pass on the visitor's address** (`Host` and `X-Forwarded-Proto`), or
  else `ELENCHUS_PUBLIC_URL` is set (§3). Either way, the System tab's
  *Address* row must be green after the first sign-in.

For reference, the Apache configuration the trial ran with:

```apache
<VirtualHost *:443>
  ServerName study.example.test
  SSLEngine on
  SSLCertificateFile /etc/pki/tls/certs/localhost.crt
  SSLCertificateKeyFile /etc/pki/tls/private/localhost.key
  ProxyPreserveHost On
  RequestHeader set X-Forwarded-Proto "https"
  ProxyTimeout 120
  ProxyPass / http://127.0.0.1:8080/
  ProxyPassReverse / http://127.0.0.1:8080/
</VirtualHost>
```

## 6. Checks before anyone else signs in

1. `https://<address>/healthz` answers from **outside** UvA (a phone off
   the university's wifi).
2. Sign in. Settings window: the model, and the API key. The System tab:
   *Address* green, the release and the libraries as expected, no alerts.
3. **One real reply.** A practice dialogue of your own, one turn, or
   *Check now* on a study's model card. Nothing else proves the model can
   be reached from this machine. Then delete the practice dialogue.
4. `sudo -u elenchus env HOME=/opt/elenchus ELENCHUS_DATA=/var/lib/elenchus
   /opt/elenchus/venv/bin/elenchus audit` — run with the service stopped,
   or from the System tab's *Consistency check*: nothing listed.

## 7. Backups and the restore test

The application backs itself up every day at 09:00 UTC; the Runbook's §7
says how. On this machine:

- **[FEIOG] The storage.** UvA storage separate from the machine, attached
  with `nofail` so that a restart without it still boots. Make the
  directory yourself, owned by `elenchus`, mode 750: the application never
  creates it, so that a share that is not attached makes the copy fail
  instead of filling the local disk. Put it in `ELENCHUS_BACKUP_COPY_DIR`
  and in the unit's `ReadWritePaths` (§4).
- **The key** is generated and set by the person who holds it, in their own
  terminal (`sudoedit /etc/elenchus/elenchus.env`, one line
  `ELENCHUS_BACKUP_KEY=` followed by the output of `openssl rand -base64
  36`), and a copy kept off this machine. Without a key, archives are plain
  and are never copied to the storage. Then `sudo systemctl restart
  elenchus` and *Back up now* on the System tab: the archive is encrypted
  and copied, and the card says so.
- **The restore, timed**, before the first pilot session: on a second
  machine [FEIOG] (or, while the data is made-up, any machine), from an
  archive on the storage and the key alone:

  ```bash
  elenchus restore elenchus-YYYYmmdd-HHMMSS.tar.gz.enc --verify-only --key-file KEYFILE
  elenchus restore elenchus-YYYYmmdd-HHMMSS.tar.gz.enc --into /path/to/new-empty-dir --key-file KEYFILE
  ```

  Start an instance on the restored directory, sign in, open a dialectic.
  Write down the date and the minutes it took.

**The application's log is part of the record.** It holds every model
call, alert and settings change, which the analysis needs afterwards. Make
sure the journal is kept on disk and kept long enough:

```bash
sudo journalctl --disk-usage; ls -d /var/log/journal    # persistent if this exists
sudo install -d /etc/systemd/journald.conf.d
printf '[Journal]\nStorage=persistent\nSystemMaxUse=2G\n' | \
     sudo tee /etc/systemd/journald.conf.d/elenchus.conf > /dev/null
sudo systemctl restart systemd-journald
```

A monthly copy of `journalctl -u elenchus -o short-iso` to the backup
storage is still to be settled. Its lines carry participant codes and
counts, never names or what anyone wrote.

## 8. Upgrades

Only between allocation blocks, never while a session is open, never on a
Monday night, and announced to the study's administrators first.

1. *Back up now* on the System tab; check the archive was copied.
2. `sudo systemctl stop elenchus`
3. Install the new release as in §2, against the new constraints list.
4. `sudo systemctl start elenchus`; check `/healthz` shows the new version,
   that `systemctl show elenchus -p MainPID` changed, and the journal.
5. One real reply (§6, step 3).

[FEIOG] Without a password prompt for these few commands, an upgrade can
be run by a script. A rule of this shape (`sudo visudo -f
/etc/sudoers.d/elenchus`, with the administrator's account name):

```
ACCOUNT ALL=(root) NOPASSWD: /usr/bin/systemctl start elenchus, /usr/bin/systemctl stop elenchus, /usr/bin/systemctl restart elenchus
ACCOUNT ALL=(elenchus) NOPASSWD: /opt/elenchus/venv/bin/pip, /opt/elenchus/venv/bin/elenchus
```

Otherwise each upgrade is run by its administrator, in their own terminal.

## 9. Monday nights

[FEIOG] The machine updates itself and may restart. Everything above comes
back by itself: the service is enabled, the storage is `nofail` and
optional in the unit, and a copy missed while it was away is made at the
next backup. An update of Python 3.12 itself (3.12.x) needs nothing; a
move to another Python version would need the environment made again
(§1–2). Sessions are not scheduled in that window.

## 10. What the trial did not cover

- An Intel processor (the trial ran on ARM; every library is published for
  both).
- FEIOG's own web server, firewall, login and network storage.
- Mail through UvA's server.
- A real model call from that network.

Each is checked on the machine itself, in §6 and §7.
