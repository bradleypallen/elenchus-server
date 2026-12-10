"""
restore.py — rebuild a data directory from a backup archive, or check
that an archive could be restored. `elenchus restore`.

A backup nobody has restored is a hope, not a backup. This is the other
half of `backup.py`: it takes one archive (decrypting it when it is
encrypted — the key comes from `ELENCHUS_BACKUP_KEY` or `--key-file`),
unpacks it, and loads every dump back into DuckDB files laid out the
way the server expects:

    {into}/platform.duckdb
    {into}/bases/{owner}/{name}.duckdb      one per dialectic
    {into}/restore-report.json              what was done, and how long

It runs **offline** and never touches a running server's files: `--into`
must be a directory that does not exist yet or is empty. To put a
restored directory into service, stop the server, move the old data
directory aside, move the restored one into its place (owned by the
service user), and start the server — `docs/OPERATIONS.md` has the
steps. `--verify-only` loads everything into memory instead and writes
nothing: it answers "does this key open this archive, and does every
database in it load?" without needing anywhere to put the result.

The report times each phase, because the study's data management plan
asks for a restore that has been tested *and timed*.

This module must stay importable without `server` or the registry: it
is what runs on a fresh machine after the old one is gone.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import pathlib
import shutil
import tarfile
import tempfile
import time
from datetime import UTC, datetime

import duckdb

from . import backup_crypto, duckdb_dump
from .db.registry import sanitize_base_name

logger = logging.getLogger(__name__)

REPORT_NAME = "restore-report.json"


class RestoreError(RuntimeError):
    """The archive can't be restored; the message is for the operator."""


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _safe_rel(value, what: str) -> str:
    """A relative path from a manifest, refused if it could leave the
    directory it is joined to. A plain archive is unauthenticated, so
    its manifest is input like any other."""
    if not isinstance(value, str) or not value:
        raise RestoreError(f"The archive's manifest has no {what}.")
    parts = pathlib.PurePosixPath(value).parts
    if value.startswith("/") or "\\" in value or any(p in ("..", "") for p in parts):
        raise RestoreError(f"The archive's manifest has an unsafe {what}: {value!r}")
    return os.path.join(*parts)


def _extract(tar_path: str, dest: str) -> str:
    """Unpack the tar.gz under `dest` and return the one directory it
    holds. Only plain files and directories with relative names are
    accepted."""
    try:
        with tarfile.open(tar_path, "r:gz") as tar:
            members = tar.getmembers()
            for m in members:
                parts = pathlib.PurePosixPath(m.name).parts
                if not (m.isfile() or m.isdir()) or m.name.startswith("/") or ".." in parts:
                    raise RestoreError(f"The archive has an entry it should not: {m.name!r}")
            kwargs = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
            tar.extractall(dest, members=members, **kwargs)
    except (tarfile.TarError, EOFError, OSError) as e:
        raise RestoreError(f"The archive could not be unpacked: {e}") from None
    roots = [
        d
        for d in sorted(os.listdir(dest))
        if os.path.isfile(os.path.join(dest, d, "platform", "schema.sql"))
    ]
    if len(roots) != 1:
        raise RestoreError("This is not an Elenchus backup: it has no platform dump.")
    return os.path.join(dest, roots[0])


def _import(dump_dir: str, db_path: str):
    """Load one `EXPORT DATABASE` dump into `db_path` (or `:memory:`)
    and return the open connection."""
    if not os.path.isfile(os.path.join(dump_dir, "schema.sql")):
        raise RestoreError("its dump is missing from the archive")
    if db_path != ":memory:":
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
    # Dumps written before 0.15.0 list a view before the view it reads.
    duckdb_dump.make_loadable(dump_dir)
    con = duckdb.connect(db_path)
    try:
        con.execute(f"IMPORT DATABASE '{duckdb_dump.sql_literal(dump_dir)}'")
    except Exception:
        con.close()
        raise
    return con


def _plan(root: str, platform_con) -> tuple[int, list[dict]]:
    """Which dump goes to which file. Format 2 archives say so in their
    manifest; older ones (`bases/{name}/`, no manifest) are worked out
    from the restored platform DB the way the server would."""
    manifest_path = os.path.join(root, "manifest.json")
    if os.path.isfile(manifest_path):
        try:
            with open(manifest_path, encoding="utf-8") as f:
                manifest = json.load(f)
            entries = [
                {
                    "id": str(b["id"]),
                    "dump": _safe_rel(b.get("dump"), "dump directory"),
                    "file": _safe_rel(b.get("file"), "file path"),
                }
                for b in manifest["bases"]
            ]
        except (ValueError, KeyError, TypeError) as e:
            raise RestoreError(f"The archive's manifest can't be read: {e}") from None
        for e in entries:
            if not e["file"].endswith(".duckdb"):
                raise RestoreError(
                    f"The archive's manifest has an unsafe file path: {e['file']!r}"
                )
        return int(manifest.get("format") or 2), entries
    owners = dict(platform_con.execute("SELECT id, owner_id FROM bases").fetchall())
    bases_dir = os.path.join(root, "bases")
    entries = []
    for name in sorted(os.listdir(bases_dir)) if os.path.isdir(bases_dir) else []:
        if not os.path.isfile(os.path.join(bases_dir, name, "schema.sql")):
            continue
        stem = sanitize_base_name(name) + ".duckdb"
        owner = owners.get(name)
        entries.append(
            {
                "id": name,
                "dump": os.path.join("bases", name),
                "file": os.path.join("bases", str(owner), stem) if owner is not None else stem,
            }
        )
    return 1, entries


def restore_archive(
    archive: str,
    into: str | None = None,
    *,
    secret: str | None = None,
    verify_only: bool = False,
) -> dict:
    """Restore `archive` into the new directory `into`, or, with
    `verify_only`, load it into memory and write nothing. Returns the
    report (also written to `{into}/restore-report.json`). Raises
    `RestoreError` when nothing could be restored; a dialectic that
    fails on its own is listed in the report with `ok` false."""
    if verify_only == (into is not None):
        raise RestoreError("Give either a directory to restore into or --verify-only.")
    if not os.path.isfile(archive):
        raise RestoreError(f"There is no file at {archive}")
    t_start = time.perf_counter()
    seconds: dict[str, float] = {}
    created = False
    if into is not None:
        into = os.path.abspath(into)
        if os.path.exists(into) and (not os.path.isdir(into) or os.listdir(into)):
            raise RestoreError(
                f"{into} exists and is not empty. Restore into a new directory: "
                "nothing is ever restored over existing data."
            )
        created = not os.path.exists(into)
        os.makedirs(into, mode=0o700, exist_ok=True)
        work = os.path.join(into, ".restore-staging")
        os.makedirs(work, mode=0o700)
    else:
        work = tempfile.mkdtemp(prefix="elenchus-verify-")
    report: dict = {
        "archive": os.path.basename(archive),
        "sha256": _sha256(archive),
        "encrypted": backup_crypto.is_encrypted(archive),
        "verify_only": verify_only,
        "into": into,
        "at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "duckdb": duckdb.__version__,
        "bases_restored": [],
        "bases_failed": [],
        "bases_missing": [],
        "ok": False,
    }
    done = False
    try:
        t = time.perf_counter()
        tar_path = archive
        if report["encrypted"]:
            if not secret:
                raise RestoreError(
                    f"This backup is encrypted. Set {backup_crypto.KEY_ENV} to the backup key, "
                    "or pass --key-file."
                )
            tar_path = os.path.join(work, "archive.tar.gz")
            try:
                backup_crypto.decrypt_file(archive, tar_path, secret)
            except (backup_crypto.BackupDecryptError, backup_crypto.BackupKeyError) as e:
                raise RestoreError(str(e)) from None
        seconds["decrypt"] = time.perf_counter() - t

        t = time.perf_counter()
        root = _extract(tar_path, os.path.join(work, "x"))
        seconds["unpack"] = time.perf_counter() - t

        t = time.perf_counter()
        try:
            platform = _import(
                os.path.join(root, "platform"),
                ":memory:" if verify_only else os.path.join(into, "platform.duckdb"),
            )
        except RestoreError:
            raise
        except Exception as e:
            raise RestoreError(f"The platform database could not be loaded: {e}") from None
        try:
            row = platform.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            report["platform_schema"] = int(row[0]) if row and row[0] else None
            report["actors"] = platform.execute("SELECT COUNT(*) FROM actors").fetchone()[0]
            registered = [r[0] for r in platform.execute("SELECT id FROM bases").fetchall()]
            report["bases_registered"] = len(registered)
            report["format"], entries = _plan(root, platform)
            if not verify_only:
                platform.execute("CHECKPOINT")
        finally:
            platform.close()
        seconds["platform"] = time.perf_counter() - t

        t = time.perf_counter()
        for e in entries:
            try:
                con = _import(
                    os.path.join(root, e["dump"]),
                    ":memory:" if verify_only else os.path.join(into, e["file"]),
                )
                try:
                    if not verify_only:
                        con.execute("CHECKPOINT")
                finally:
                    con.close()
                report["bases_restored"].append(e["id"])
            except Exception as err:
                logger.exception("Restore failed for base %r", e["id"])
                report["bases_failed"].append({"id": e["id"], "error": str(err)})
        seconds["dialectics"] = time.perf_counter() - t
        planned = {e["id"] for e in entries}
        report["bases_missing"] = sorted(b for b in registered if b not in planned)
        report["ok"] = not report["bases_failed"] and not report["bases_missing"]
        done = True
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if not done and into is not None:
            # Nothing usable was produced: don't leave a directory that
            # looks like a data directory and isn't one.
            with contextlib.suppress(OSError):
                if created:
                    shutil.rmtree(into)
                else:
                    for name in os.listdir(into):
                        path = os.path.join(into, name)
                        shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
    seconds["total"] = time.perf_counter() - t_start
    report["seconds"] = {k: round(v, 3) for k, v in seconds.items()}
    if into is not None:
        with open(os.path.join(into, REPORT_NAME), "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
    logger.info("Restore report: %s", json.dumps(report, ensure_ascii=False))
    return report


def render(report: dict) -> str:
    """The report as the operator reads it."""
    s = report["seconds"]
    lines = [
        ("Checked" if report["verify_only"] else "Restored") + f" {report['archive']}",
        f"  sha256            {report['sha256']}",
        f"  encrypted         {'yes' if report['encrypted'] else 'no'}",
        f"  platform schema   {report.get('platform_schema')}",
        f"  accounts          {report.get('actors')}",
        f"  dialectics        {len(report['bases_restored'])} of "
        f"{report.get('bases_registered')} registered",
        f"  time              {s['total']:.1f} s in all (decrypt {s.get('decrypt', 0):.1f}, "
        f"unpack {s.get('unpack', 0):.1f}, platform {s.get('platform', 0):.1f}, "
        f"dialectics {s.get('dialectics', 0):.1f})",
    ]
    if report["into"]:
        lines.append(f"  into              {report['into']}")
    for f in report["bases_failed"]:
        lines.append(f"  FAILED            {f['id']}: {f['error']}")
    for b in report["bases_missing"]:
        lines.append(f"  NOT IN ARCHIVE    {b} (registered, but the backup has no dump of it)")
    if report["ok"]:
        lines.append(
            "Everything in the archive loaded."
            if report["verify_only"]
            else "Done. The directory is ready to be put in place of the data directory."
        )
    else:
        lines.append("NOT complete: see the lines above.")
    return "\n".join(lines)


def run_cli(args) -> int:
    """`elenchus restore ARCHIVE (--into DIR | --verify-only)`."""
    secret = None
    try:
        if args.key_file:
            with open(args.key_file, encoding="utf-8") as f:
                secret = backup_crypto.check_key(f.readline())
        else:
            secret = backup_crypto.key_from_env()
        report = restore_archive(
            args.archive, args.into, secret=secret, verify_only=args.verify_only
        )
    except (RestoreError, backup_crypto.BackupKeyError, OSError) as e:
        print(f"Restore failed: {e}")
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=False) if args.json else render(report))
    return 0 if report["ok"] else 1
