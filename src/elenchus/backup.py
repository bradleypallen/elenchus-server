"""
backup.py — snapshot the platform DB and every per-base DuckDB file,
encrypt the snapshot, copy it off the machine, and keep each place tidy.

**The snapshot.** DuckDB's `EXPORT DATABASE 'path/'` writes a consistent
SQL+CSV dump of the database a connection is attached to. Each dump is
taken through its own cursor, so it is an MVCC snapshot of committed
state whatever else is happening on the connection, and goes through
`duckdb_dump.export_database`, which puts its `schema.sql` in an order
`IMPORT DATABASE` can load (DuckDB's own order can't be). We collect the
platform dump (`platform/`), one dump per registered base (under the
base's own file path, `bases/{owner}/{file stem}/`) and a
`manifest.json` saying what is where into a staging directory, and
tar.gz the lot as `elenchus-{YYYYmmdd-HHMMSS}.tar.gz` (the time is
UTC).

**Encryption.** With `ELENCHUS_BACKUP_KEY` set, the tar.gz is replaced
by `….tar.gz.enc` (`backup_crypto.py`: AES-256-GCM in authenticated
chunks, key derived with scrypt) before anything else looks at it.
Without a key the archive stays plain and stays on the machine.

**The copy off the machine.** `ELENCHUS_BACKUP_COPY_DIR` names a
directory on storage the machine doesn't own (a mounted share). After
every run, every encrypted archive in the local directory that isn't
there yet is copied, verified by SHA-256 and renamed into place, so a
day the share was down heals at the next run. A plain archive is
**never** copied there: storage we don't control only ever sees
ciphertext. The directory is never created — a missing mount point
must fail, not fill the local disk.

**Retention.** An archive is deleted once it is older than
`ELENCHUS_BACKUP_RETENTION_DAYS` (default 14; 0 = keep everything), in
both places, after every run. The newest archive in a place is always
kept, so a schedule that has stopped can't delete the last backup. Age
is what the study promises a participant who withdraws: their data
leaves the backups within the retention period.

**The record.** Every run — scheduled, after a study session, or by
hand; finished or failed — is one row in `backup_runs` (platform migration `0027`) and one INFO
line in the server log; failures raise alerts. `status()` is what the
System tab shows.

This module runs **in-process**: it reuses the running registry's
connections, because DuckDB allows one process per file. `run()` is the
whole pipeline and is what the admin route and the scheduler
(`backup_schedule.py`) call; it holds each base's lock while that base
is dumped, so a dump can't begin inside a turn's transaction.
`make_backup()` is the snapshot step alone, for tests and scripts.
Restoring is `restore.py` (`elenchus restore`).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import tarfile
import threading
import time as time_mod
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta

from . import alerting, backup_crypto, duckdb_dump
from .db import get_registry
from .db import platform as pdb

logger = logging.getLogger(__name__)

DEFAULT_RETENTION = 14  # archives, for the legacy `keep=` count
ARCHIVE_RE = re.compile(r"^elenchus-(\d{8}-\d{6})\.tar\.gz(\.enc)?$")
PLAIN_SUFFIX = ".tar.gz"
ENC_SUFFIX = PLAIN_SUFFIX + backup_crypto.ENC_SUFFIX

AT_ENV = "ELENCHUS_BACKUP_AT"
DEFAULT_AT = "09:00"
RETENTION_ENV = "ELENCHUS_BACKUP_RETENTION_DAYS"
DEFAULT_RETENTION_DAYS = 14
COPY_ENV = "ELENCHUS_BACKUP_COPY_DIR"

# A scheduled backup that hasn't happened this long after its time is
# reported as overdue: the scheduler looks every few minutes and
# retries hourly, so by then something is wrong.
OVERDUE_AFTER = timedelta(minutes=90)
# The same for the backup after a study session, which is made within
# a quarter of an hour and retried every ten minutes.
SESSION_OVERDUE_AFTER = timedelta(minutes=45)
# How long after a session's step everything it stores is surely stored:
# longer than a whole model call (90 seconds unless set otherwise).
SESSION_SETTLE = timedelta(minutes=3)

RUN_KINDS = ("scheduled", "after_session", "manual")

# The archive's layout: 2 = dumps under the base's file path, listed in
# manifest.json (0.15.0). Archives without a manifest are format 1:
# `bases/{name}/`, the name as typed.
MANIFEST_FORMAT = 2

# One backup at a time. Not waited on: a second request is told a
# backup is already running, and the scheduler tries again later.
_RUN_LOCK = threading.Lock()


class BackupBusy(RuntimeError):
    """A backup is already running."""


# ── Policy (read from the environment each time) ─────────────────────


@dataclass(frozen=True)
class Policy:
    at: time | None  # daily time of the scheduled backup, UTC; None = off
    retention_days: int  # 0 = never delete
    copy_dir: str | None


def _parse_at(raw: str) -> time | None:
    raw = raw.strip().lower()
    if raw in ("off", "none", "never", "no", "false", "0"):
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        return time(int(m.group(1)), int(m.group(2)))
    raise ValueError(raw)


def policy() -> Policy:
    raw_at = os.environ.get(AT_ENV, "").strip() or DEFAULT_AT
    try:
        at = _parse_at(raw_at)
    except ValueError:
        logger.warning(
            "Ignoring %s=%r: not HH:MM or 'off'; using %s UTC", AT_ENV, raw_at, DEFAULT_AT
        )
        at = _parse_at(DEFAULT_AT)
    raw_days = os.environ.get(RETENTION_ENV, "").strip()
    days = DEFAULT_RETENTION_DAYS
    if raw_days:
        try:
            days = int(raw_days)
            if days < 0:
                raise ValueError(raw_days)
        except ValueError:
            logger.warning(
                "Ignoring %s=%r: not a number of days; using %d",
                RETENTION_ENV,
                raw_days,
                DEFAULT_RETENTION_DAYS,
            )
            days = DEFAULT_RETENTION_DAYS
    copy_dir = os.environ.get(COPY_ENV, "").strip() or None
    return Policy(at=at, retention_days=days, copy_dir=copy_dir)


def now_utc() -> datetime:
    """Naive UTC, the form every timestamp of this module is stored in."""
    return datetime.now(UTC).replace(tzinfo=None)


def slot_before(now: datetime, at: time) -> datetime:
    """The most recent scheduled instant at or before `now`."""
    today = datetime.combine(now.date(), at)
    return today if now >= today else today - timedelta(days=1)


def log_policy() -> None:
    """Say at startup what will happen to backups, and what won't."""
    pol = policy()
    key = backup_crypto.key_status()
    logger.info(
        "Backups: %s; kept %s; %s; copy to %s",
        f"daily at {pol.at:%H:%M} UTC and after each study session" if pol.at else "no schedule",
        f"{pol.retention_days} days" if pol.retention_days else "for ever",
        "encrypted" if key["configured"] else "NOT encrypted",
        pol.copy_dir or "nowhere",
    )
    if key["problem"]:
        logger.error("Backups will fail until this is fixed: %s", key["problem"])
    elif not key["configured"]:
        logger.warning(
            "%s is not set: backups are written unencrypted and stay on this machine",
            backup_crypto.KEY_ENV,
        )
        if pol.copy_dir:
            logger.error(
                "%s is set but %s is not: nothing will be copied there, "
                "because unencrypted backups never leave this machine",
                COPY_ENV,
                backup_crypto.KEY_ENV,
            )


# ── The snapshot ─────────────────────────────────────────────────────


def _new_staging(output_dir: str) -> tuple[str, str]:
    """A timestamp no archive in `output_dir` uses yet, and its staging
    directory. Two backups in one second get consecutive seconds."""
    os.makedirs(output_dir, exist_ok=True)
    t = datetime.now(UTC).replace(microsecond=0, tzinfo=None)
    while True:
        ts = t.strftime("%Y%m%d-%H%M%S")
        taken = (f".staging-{ts}", f"elenchus-{ts}{PLAIN_SUFFIX}", f"elenchus-{ts}{ENC_SUFFIX}")
        if not any(os.path.exists(os.path.join(output_dir, n)) for n in taken):
            break
        t += timedelta(seconds=1)
    staging = os.path.join(output_dir, f".staging-{ts}")
    os.makedirs(staging)
    return ts, staging


def _export_platform(reg, staging: str) -> None:
    dst = os.path.join(staging, "platform")
    with reg.platform_lock:
        duckdb_dump.export_database(reg.platform_con(), dst)
    logger.info("Backed up platform DB → %s", dst)


def _export_con(con, dst: str) -> None:
    """Dump the database behind `con` through a cursor of its own: a
    separate connection to the same database, so the dump is a snapshot
    of committed state and can't disturb, or be disturbed by, whatever
    another thread is reading on `con`."""
    cur = con.cursor()
    try:
        duckdb_dump.export_database(cur, dst)
    finally:
        cur.close()


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _seal(staging: str, output_dir: str, ts: str, secret: str | None) -> dict:
    """tar.gz the staging directory; encrypt the result if there is a
    key. The plain archive never outlives this function when there is."""
    plain = os.path.join(output_dir, f"elenchus-{ts}{PLAIN_SUFFIX}")
    with tarfile.open(plain, "w:gz") as tar:
        tar.add(staging, arcname=f"elenchus-{ts}")
    archive = plain
    if secret:
        archive = os.path.join(output_dir, f"elenchus-{ts}{ENC_SUFFIX}")
        try:
            backup_crypto.encrypt_file(plain, archive, secret)
        finally:
            with contextlib.suppress(OSError):
                os.remove(plain)
    # An archive holds everything; only the service user needs to read it.
    with contextlib.suppress(OSError):
        os.chmod(archive, 0o600)
    return {
        "archive": archive,
        "encrypted": bool(secret),
        "size_bytes": os.path.getsize(archive),
        "sha256": _sha256(archive),
    }


def _dump_plan(reg, data_dir: str) -> list[dict]:
    """Where each registered base's dump goes inside the archive.

    The directory is the base's own file path under the data directory
    with the extension dropped (`bases/7/Kinds_of_tides`; `flat/…` for a
    legacy file at the top level). It is never built from the base's
    name: a name is whatever its owner typed, and until 0.15.0 a
    dialectic called `../../somewhere` made the backup write its dump
    there."""
    root = os.path.abspath(data_dir)
    plan = []
    for base in pdb.list_bases(reg.platform_con()):
        rel = os.path.relpath(os.path.abspath(reg.db_path(base["id"])), root)
        stem = rel[: -len(".duckdb")] if rel.endswith(".duckdb") else rel
        inside = not (os.path.isabs(rel) or rel.split(os.sep)[0] == os.pardir)
        plan.append(
            {
                "id": base["id"],
                "owner_id": base["owner_id"],
                "file": rel.replace(os.sep, "/") if inside else None,
                "dump": (stem if os.sep in stem else os.path.join("flat", stem)).replace(
                    os.sep, "/"
                )
                if inside
                else None,
            }
        )
    return plan


def _write_manifest(staging: str, ts: str, reg, dumped: list[dict], failed: list[dict]) -> None:
    """What is in the archive, for `restore.py` and for whoever opens
    one by hand: where each dialectic's dump is and which file it was,
    and which releases wrote it."""
    import duckdb

    from . import __version__ as elenchus_version

    row = (
        reg.platform_con().execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    )
    manifest = {
        "format": MANIFEST_FORMAT,
        "made_utc": datetime.strptime(ts, "%Y%m%d-%H%M%S").strftime("%Y-%m-%dT%H:%M:%SZ"),
        "elenchus": elenchus_version,
        "duckdb": duckdb.__version__,
        "platform_schema": int(row[0]) if row and row[0] else None,
        "platform_dump": "platform",
        "bases": dumped,
        "bases_failed": failed,
    }
    with open(os.path.join(staging, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)


def _result(ts: str, dumped: list[dict], failed: list[dict], sealed: dict) -> dict:
    return {
        "timestamp": ts,
        "bases_dumped": [b["id"] for b in dumped],
        "bases_failed": failed,
        **sealed,
    }


def make_backup(
    data_dir: str, output_dir: str | None = None, *, secret: str | None = None
) -> dict:
    """Snapshot the platform DB and every registered base into a single
    archive, encrypted when `secret` is given. Returns its metadata.

    The archive lives at ``{output_dir}/elenchus-{YYYYmmdd-HHMMSS}.tar.gz``
    (`.tar.gz.enc` when encrypted; default directory
    ``{data_dir}/backups/``). The staging directory is removed after the
    archive is sealed. This is the snapshot step alone and takes no
    per-base lock; the server's own backups go through `run()`.
    """
    if output_dir is None:
        output_dir = os.path.join(data_dir, "backups")
    ts, staging = _new_staging(output_dir)
    dumped: list[dict] = []
    failed: list[dict] = []
    try:
        reg = get_registry()
        _export_platform(reg, staging)
        for entry in _dump_plan(reg, data_dir):
            base_id = entry["id"]
            try:
                if entry["dump"] is None:
                    raise ValueError("its file is outside the data directory")
                # A transient hold: a base opened only for the backup is
                # closed again as soon as its dump is written, so a
                # hundred bases don't stay open for the next quarter hour.
                with reg.hold(base_id, transient=True) as handle:
                    _export_con(handle.state.base.con, os.path.join(staging, entry["dump"]))
                dumped.append(entry)
                logger.info("Backed up base %r", base_id)
            except Exception as e:
                logger.exception("Backup failed for base %r", base_id)
                failed.append({"id": base_id, "error": str(e)})
        _write_manifest(staging, ts, reg, dumped, failed)
        return _result(ts, dumped, failed, _seal(staging, output_dir, ts, secret))
    finally:
        shutil.rmtree(staging, ignore_errors=True)


async def _make_backup_locked(data_dir: str, output_dir: str, secret: str | None) -> dict:
    """`make_backup` for the running server: the same steps, each in a
    worker thread, with every base dumped under its own lock — the lock
    the message and text routes hold while they change a base."""
    ts, staging = await asyncio.to_thread(_new_staging, output_dir)
    dumped: list[dict] = []
    failed: list[dict] = []
    try:
        reg = get_registry()
        await asyncio.to_thread(_export_platform, reg, staging)
        for entry in _dump_plan(reg, data_dir):
            base_id = entry["id"]
            try:
                if entry["dump"] is None:
                    raise ValueError("its file is outside the data directory")
                with reg.hold(base_id, transient=True) as handle:
                    async with handle.lock:
                        await asyncio.to_thread(
                            _export_con,
                            handle.state.base.con,
                            os.path.join(staging, entry["dump"]),
                        )
                dumped.append(entry)
            except Exception as e:
                logger.exception("Backup failed for base %r", base_id)
                failed.append({"id": base_id, "error": str(e)})
        await asyncio.to_thread(_write_manifest, staging, ts, reg, dumped, failed)
        sealed = await asyncio.to_thread(_seal, staging, output_dir, ts, secret)
        return _result(ts, dumped, failed, sealed)
    finally:
        await asyncio.to_thread(shutil.rmtree, staging, True)


# ── Listing and retention ────────────────────────────────────────────


def archive_time(path: str) -> datetime | None:
    """When an archive was made (naive UTC), from its name."""
    m = ARCHIVE_RE.match(os.path.basename(path))
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y%m%d-%H%M%S")
    except ValueError:
        return None


def list_backups(output_dir: str) -> list[str]:
    """Absolute paths of every backup archive in `output_dir`, plain
    or encrypted, newest first. Anything not named like one of ours is
    not a backup and is never listed, copied or deleted."""
    if not os.path.isdir(output_dir):
        return []
    names = [n for n in os.listdir(output_dir) if ARCHIVE_RE.match(n)]
    return [os.path.join(output_dir, n) for n in sorted(names, reverse=True)]


def prune_backups(output_dir: str, keep: int = DEFAULT_RETENTION) -> list[str]:
    """Delete every archive beyond the `keep` newest. Returns the list
    of paths actually removed. (Retention by count, for a caller that
    asks for it; the server's own rule is `prune_by_age`.)"""
    if keep < 0:
        raise ValueError("keep must be non-negative")
    return _remove(list_backups(output_dir)[keep:])


def prune_by_age(output_dir: str, days: int, *, now: datetime | None = None) -> list[str]:
    """Delete every archive older than `days` days, except the newest
    one in the directory, which is always kept. `days` of 0 deletes
    nothing. An archive whose name carries no readable time is judged
    by its modification time."""
    if days <= 0:
        return []
    cutoff = (now or now_utc()) - timedelta(days=days)
    doomed = []
    for path in list_backups(output_dir)[1:]:
        made = archive_time(path)
        if made is None:
            with contextlib.suppress(OSError):
                made = datetime.fromtimestamp(os.path.getmtime(path), UTC).replace(tzinfo=None)
        if made is not None and made < cutoff:
            doomed.append(path)
    return _remove(doomed)


def _remove(paths: list[str]) -> list[str]:
    removed: list[str] = []
    for old in paths:
        try:
            os.remove(old)
            removed.append(old)
            logger.info("Pruned old backup %s", old)
        except OSError as e:
            logger.warning("Failed to prune %s: %s", old, e)
    return removed


# ── The copy off the machine ─────────────────────────────────────────


def _separate(a: str, b: str) -> bool | None:
    """Whether two directories are on different filesystems. None when
    it can't be told. Same filesystem means the 'copy off the machine'
    is on the machine's own disk — or its share isn't mounted."""
    try:
        return os.stat(a).st_dev != os.stat(b).st_dev
    except OSError:
        return None


def sync_copy(local_dir: str, copy_dir: str | None) -> dict:
    """Bring `copy_dir` up to date with the encrypted archives in
    `local_dir`. Returns `{outcome, copied, detail, separate}` with
    outcome one of `not_configured`, `copied`, `up_to_date`,
    `refused_unencrypted` (the newest archive is plain, so it stayed
    here) or `failed`. Never raises."""
    out = {"outcome": "not_configured", "copied": [], "detail": "", "separate": None}
    if not copy_dir:
        return out
    try:
        if not os.path.isdir(copy_dir):
            raise OSError(f"{copy_dir} does not exist (is the storage mounted?)")
        out["separate"] = _separate(local_dir, copy_dir)
        for name in os.listdir(copy_dir):
            if name.endswith(".part") and ARCHIVE_RE.match(name[: -len(".part")]):
                os.remove(os.path.join(copy_dir, name))
        local = list_backups(local_dir)
        for src in reversed([p for p in local if p.endswith(ENC_SUFFIX)]):
            name = os.path.basename(src)
            dst = os.path.join(copy_dir, name)
            if os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(src):
                continue
            part = dst + ".part"
            with open(src, "rb") as fin, open(part, "wb") as fout:
                shutil.copyfileobj(fin, fout, 1 << 20)
                fout.flush()
                os.fsync(fout.fileno())
            if _sha256(part) != _sha256(src):
                os.remove(part)
                raise OSError(f"{name} did not read back as written")
            os.replace(part, dst)
            out["copied"].append(name)
            logger.info("Copied backup %s → %s", name, copy_dir)
        if local and not local[0].endswith(ENC_SUFFIX):
            out["outcome"] = "refused_unencrypted"
            out["detail"] = (
                f"The newest backup is not encrypted ({backup_crypto.KEY_ENV} is not set), "
                "so it was not copied."
            )
        else:
            out["outcome"] = "copied" if out["copied"] else "up_to_date"
    except Exception as e:
        logger.exception("Copying backups to %s failed", copy_dir)
        out["outcome"] = "failed"
        out["detail"] = str(e)
    return out


# ── The record ───────────────────────────────────────────────────────


def record_run(con, row: dict) -> None:
    cols = (
        "started_at",
        "finished_at",
        "run_kind",
        "actor_id",
        "outcome",
        "archive",
        "size_bytes",
        "sha256",
        "encrypted",
        "bases_dumped",
        "bases_failed",
        "copy_outcome",
        "copy_detail",
        "pruned_local",
        "pruned_copy",
        "duration_ms",
        "error",
    )
    con.execute(
        f"INSERT INTO backup_runs ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        [row.get(c) for c in cols],
    )


def waiting_since(con) -> tuple[datetime, datetime] | None:
    """When the oldest and the newest session step that no backup is
    sure to hold asked for one, or None if every step is in a backup.

    A request is met by a backup of any kind that did not fail and
    started at least `SESSION_SETTLE` after it. Not simply after it: a
    task ended by the clock changes state first and stores its text when
    the turn in progress has let go of the dialectic, which can be a
    whole model call later."""
    (good,) = con.execute(
        "SELECT max(started_at) FROM backup_runs WHERE outcome != 'failed'"
    ).fetchone()
    held_up_to = good - SESSION_SETTLE if good else datetime(1970, 1, 1)
    oldest, newest = con.execute(
        "SELECT min(requested_at_utc), max(requested_at_utc) FROM backup_requests "
        "WHERE requested_at_utc > ?",
        [held_up_to],
    ).fetchone()
    return (oldest, newest) if oldest else None


def _iso(ts: datetime | None) -> str | None:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def recent_runs(con, limit: int = 10, *, since: datetime | None = None) -> list[dict]:
    """The newest runs, newest first; `since` limits them to runs that
    started at or after that time."""
    rows = con.execute(
        "SELECT id, started_at, finished_at, run_kind, actor_id, outcome, archive, size_bytes, "
        "sha256, encrypted, bases_dumped, bases_failed, copy_outcome, copy_detail, "
        "pruned_local, pruned_copy, duration_ms, error FROM backup_runs "
        "WHERE started_at >= ? ORDER BY id DESC LIMIT ?",
        [since or datetime(1970, 1, 1), max(1, min(int(limit), 500))],
    ).fetchall()
    keys = (
        "id",
        "started_at",
        "finished_at",
        "run_kind",
        "actor_id",
        "outcome",
        "archive",
        "size_bytes",
        "sha256",
        "encrypted",
        "bases_dumped",
        "bases_failed",
        "copy_outcome",
        "copy_detail",
        "pruned_local",
        "pruned_copy",
        "duration_ms",
        "error",
    )
    out = []
    for r in rows:
        d = dict(zip(keys, r, strict=True))
        d["started_raw"] = d["started_at"]
        d["started_at"] = _iso(d["started_at"])
        d["finished_at"] = _iso(d["finished_at"])
        out.append(d)
    return out


# ── The whole pipeline ───────────────────────────────────────────────


def _alert(severity: alerting.Severity, category: str, subject: str, body: str = "") -> None:
    try:
        alerting.dispatch(
            alerting.Alert(severity=severity, category=category, subject=subject, body=body)
        )
    except Exception:
        logger.exception("Could not raise the %s alert", category)


async def run(
    data_dir: str,
    *,
    run_kind: str,
    actor_id: int | None = None,
    output_dir: str | None = None,
    keep: int | None = None,
) -> dict:
    """Make a backup and do everything that follows from one: encrypt,
    delete what is too old, copy off the machine, record, alert.

    Raises `BackupBusy` if one is already running. Never raises for a
    backup that went wrong: the returned `outcome` is `ok`, `partial`
    (the archive exists but a dialectic could not be dumped) or
    `failed`, and the same is in `backup_runs`.

    `output_dir` and `keep` are the manual route's old options: another
    directory to write to (then nothing is copied anywhere), and
    retention by count in place of the age rule.
    """
    assert run_kind in RUN_KINDS, run_kind
    if not _RUN_LOCK.acquire(blocking=False):
        raise BackupBusy("A backup is already running.")
    started = now_utc()
    t0 = time_mod.monotonic()
    pol = policy()
    local_dir = os.path.join(data_dir, "backups")
    custom = output_dir is not None and os.path.abspath(output_dir) != os.path.abspath(local_dir)
    target = output_dir if custom else local_dir
    res: dict = {
        "outcome": "failed",
        "archive": None,
        "timestamp": None,
        "bases_dumped": [],
        "bases_failed": [],
        "encrypted": False,
        "size_bytes": None,
        "sha256": None,
        "pruned": [],
        "pruned_copy": [],
        "copy": {"outcome": "not_configured", "copied": [], "detail": "", "separate": None},
        "error": None,
    }
    try:
        try:
            secret = backup_crypto.key_from_env()
            res.update(await _make_backup_locked(data_dir, target, secret))
            res["outcome"] = "partial" if res["bases_failed"] else "ok"
            if keep is not None:
                res["pruned"] = await asyncio.to_thread(prune_backups, target, keep)
            else:
                res["pruned"] = await asyncio.to_thread(prune_by_age, target, pol.retention_days)
            if not custom:
                res["copy"] = await asyncio.to_thread(sync_copy, local_dir, pol.copy_dir)
                if pol.copy_dir and res["copy"]["outcome"] != "failed":
                    res["pruned_copy"] = await asyncio.to_thread(
                        prune_by_age, pol.copy_dir, pol.retention_days
                    )
        except Exception as e:
            logger.exception("Backup failed")
            res["outcome"] = "failed"
            res["error"] = str(e) or type(e).__name__
        res["duration_ms"] = int((time_mod.monotonic() - t0) * 1000)
        res["run_kind"] = run_kind
        name = os.path.basename(res["archive"]) if res["archive"] else None
        try:
            reg = get_registry()
            with reg.platform_lock:
                record_run(
                    reg.platform_con(),
                    {
                        "started_at": started,
                        "finished_at": now_utc(),
                        "run_kind": run_kind,
                        "actor_id": actor_id,
                        "outcome": res["outcome"],
                        "archive": name,
                        "size_bytes": res["size_bytes"],
                        "sha256": res["sha256"],
                        "encrypted": res["encrypted"],
                        "bases_dumped": len(res["bases_dumped"]),
                        "bases_failed": len(res["bases_failed"]),
                        "copy_outcome": res["copy"]["outcome"],
                        "copy_detail": (res["copy"]["detail"] or "")[:1000],
                        "pruned_local": len(res["pruned"]),
                        "pruned_copy": len(res["pruned_copy"]),
                        "duration_ms": res["duration_ms"],
                        "error": (res["error"] or "")[:1000] or None,
                    },
                )
        except Exception:
            logger.exception("Could not record the backup run")
        logger.info(
            "Backup run: kind=%s outcome=%s archive=%s bytes=%s sha256=%s encrypted=%s "
            "bases=%d failed=%d copy=%s copied=%d pruned_local=%d pruned_copy=%d ms=%d "
            "actor=%s error=%s",
            run_kind,
            res["outcome"],
            name,
            res["size_bytes"],
            res["sha256"],
            res["encrypted"],
            len(res["bases_dumped"]),
            len(res["bases_failed"]),
            res["copy"]["outcome"],
            len(res["copy"]["copied"]),
            len(res["pruned"]),
            len(res["pruned_copy"]),
            res["duration_ms"],
            actor_id,
            res["error"],
        )
        _raise_alerts(res, pol)
        return res
    finally:
        _RUN_LOCK.release()


def _raise_alerts(res: dict, pol: Policy) -> None:
    high, medium = alerting.Severity.HIGH, alerting.Severity.MEDIUM
    what = {
        "scheduled": "The scheduled backup",
        "after_session": "The backup after a study session",
    }.get(res.get("run_kind"), "A backup")
    if res["outcome"] == "failed":
        _alert(high, "backup.failed", f"{what} failed", res["error"] or "")
        return
    if res["outcome"] == "partial":
        ids = ", ".join(str(f["id"]) for f in res["bases_failed"][:20])
        _alert(
            high,
            "backup.partial",
            f"{what} left out {len(res['bases_failed'])} dialectic(s)",
            f"Could not be dumped: {ids}. Everything else is in the archive.",
        )
    copy = res["copy"]
    if copy["outcome"] == "failed":
        _alert(
            high,
            "backup.copy_failed",
            "The backup was made but could not be copied off the machine",
            f"{pol.copy_dir}: {copy['detail']}. It will be copied at the next backup that can.",
        )
    elif copy["outcome"] == "refused_unencrypted":
        _alert(
            high,
            "backup.copy_refused",
            "The backup was not copied off the machine because it is not encrypted",
            copy["detail"],
        )
    elif copy["separate"] is False:
        _alert(
            medium,
            "backup.copy_same_disk",
            "The backup copy is on the same disk as the data",
            f"{pol.copy_dir} is on the same filesystem as the data directory. If it is "
            "meant to be a mounted share, the share is not mounted.",
        )


# ── What the System tab shows ────────────────────────────────────────


def _dir_summary(path: str) -> dict:
    archives = list_backups(path)
    newest = archives[0] if archives else None
    return {
        "archives": len(archives),
        "newest": os.path.basename(newest) if newest else None,
        "newest_utc": _iso(archive_time(newest)) if newest else None,
        "newest_encrypted": bool(newest and newest.endswith(ENC_SUFFIX)),
    }


def status(
    data_dir: str, con, *, now: datetime | None = None, up_since: datetime | None = None
) -> dict:
    """Schedule, encryption, the two places, and the recent runs — with
    no secret and nothing read from inside an archive.

    `up_since` (naive UTC) is when the server started. A backup the
    server was down for is owed, not overdue, until the scheduler has
    had time to catch up: `due_now` says it is about to be made,
    `overdue` that it should have been by now and wasn't."""
    now = now or now_utc()
    pol = policy()
    local_dir = os.path.join(data_dir, "backups")
    runs = recent_runs(con, 10)
    schedule: dict = {
        "enabled": pol.at is not None,
        "at_utc": f"{pol.at:%H:%M}" if pol.at else None,
        "next_utc": None,
        "overdue": False,
        "due_now": False,
        "session_waiting": False,
        "session_overdue": False,
    }
    if pol.at is not None:
        slot = slot_before(now, pol.at)
        schedule["next_utc"] = _iso(slot + timedelta(days=1))
        done = any(
            r["run_kind"] == "scheduled" and r["outcome"] != "failed"
            for r in recent_runs(con, 50, since=slot)
        )
        if done:
            pass
        elif now - max(slot, up_since or slot) > OVERDUE_AFTER:
            schedule["overdue"] = True
        else:
            schedule["due_now"] = True
            schedule["next_utc"] = _iso(slot)
        waiting = waiting_since(con)
        if waiting:
            late = now - max(waiting[0], up_since or waiting[0]) > SESSION_OVERDUE_AFTER
            schedule["session_overdue"] = late
            schedule["session_waiting"] = not late
    copy: dict = {"configured": bool(pol.copy_dir), "dir": pol.copy_dir}
    if pol.copy_dir:
        reachable = os.path.isdir(pol.copy_dir)
        copy["reachable"] = reachable
        copy["separate"] = _separate(local_dir, pol.copy_dir) if reachable else None
        copy.update(_dir_summary(pol.copy_dir) if reachable else {"archives": 0, "newest": None})
    for r in runs:
        r.pop("started_raw", None)
    return {
        "schedule": schedule,
        "key": backup_crypto.key_status(),
        "retention_days": pol.retention_days,
        "local": {"dir": local_dir, **_dir_summary(local_dir)},
        "copy": copy,
        "runs": runs,
        "last_ok": next((r for r in runs if r["outcome"] != "failed"), None),
    }
