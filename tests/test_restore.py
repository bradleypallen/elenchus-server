"""Tests for restore.py — a backup is only as good as its restore.

The round trip is the point: build real data, back it up encrypted,
restore it somewhere new, and open the result with the same code the
server uses.
"""

import argparse
import asyncio
import contextlib
import io
import json
import os
import shutil
import sys
import tarfile
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from elenchus import auth, backup, backup_crypto, restore
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.db.registry import DBRegistry
from elenchus.server import app, main

_data_dir = os.environ["ELENCHUS_DATA"]
client = TestClient(app)
KEY = "a-long-enough-backup-key-for-tests"
ODD = "Kinds of tides / second try"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()

    def wipe():
        with reg.platform_lock:
            for table in ("auth_sessions", "sessions", "bases", "actors", "backup_runs", "alerts"):
                con.execute(f"DELETE FROM {table}")
        for _name, handle in list(reg._handles.items()):
            with contextlib.suppress(Exception):
                handle.state.base.con.close()
        reg._handles.clear()
        for sub in ("bases", "backups"):
            shutil.rmtree(os.path.join(_data_dir, sub), ignore_errors=True)

    wipe()
    client.cookies.clear()
    for var in (backup_crypto.KEY_ENV, backup.COPY_ENV, backup.RETENTION_ENV, backup.AT_ENV):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(backup_crypto, "SCRYPT_LOG2_N", 10)
    yield
    client.cookies.clear()
    wipe()


def _user_with_base(email: str, name: str, commitments: tuple[str, ...] = ()) -> int:
    con = get_registry().platform_con()
    user_id = pdb.create_actor(
        con,
        kind="user",
        email=email,
        display_name=email.split("@")[0],
        password_hash=auth.hash_password("pw"),
    )
    client.cookies.clear()
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(user_id))
    r = client.post("/api/dialectics", json={"name": name, "topic": name})
    assert r.status_code == 200, r.text
    state = get_registry().get(name)
    for prop in commitments:
        state.commit(prop)
    return user_id


def _world() -> dict:
    """Two people, three dialectics, something written in each."""
    ada = _user_with_base("ada@example.org", "alpha", ("Tides are periodic.", "The moon matters."))
    _user_with_base(
        "ada@example.org".replace("ada", "bo"), ODD, ("A spring tide is not seasonal.",)
    )
    client.cookies.clear()
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(ada))
    r = client.post("/api/dialectics", json={"name": "beta", "topic": "beta"})
    assert r.status_code == 200, r.text
    reg = get_registry()
    return {name: reg.get(name).to_dict() for name in ("alpha", ODD, "beta")}


def _backup(secret: str | None = KEY) -> str:
    return backup.make_backup(_data_dir, secret=secret)["archive"]


class TestRoundTrip:
    def test_an_encrypted_backup_comes_back_as_a_working_data_directory(self, tmp_path):
        before = _world()
        con = get_registry().platform_con()
        actors = con.execute("SELECT id, email, kind FROM actors ORDER BY id").fetchall()
        bases = con.execute("SELECT id, owner_id FROM bases ORDER BY id").fetchall()
        archive = _backup()
        into = tmp_path / "restored"

        report = restore.restore_archive(archive, str(into), secret=KEY)

        assert report["ok"] is True and report["encrypted"] is True
        assert report["format"] == backup.MANIFEST_FORMAT
        assert sorted(report["bases_restored"]) == sorted(before)
        assert report["bases_failed"] == [] and report["bases_missing"] == []
        assert report["actors"] == 2 and report["bases_registered"] == 3
        assert set(report["seconds"]) == {"decrypt", "unpack", "platform", "dialectics", "total"}
        assert json.loads((into / restore.REPORT_NAME).read_text())["sha256"] == report["sha256"]
        # Nothing decrypted is left lying about.
        assert sorted(p.name for p in into.iterdir()) == [
            "bases",
            "platform.duckdb",
            restore.REPORT_NAME,
        ]

        # The same code the server uses opens it and finds the same things.
        reg = DBRegistry(str(into))
        try:
            assert reg.migrate_platform() == report["platform_schema"]
            pcon = reg.platform_con()
            assert (
                pcon.execute("SELECT id, email, kind FROM actors ORDER BY id").fetchall() == actors
            )
            assert pcon.execute("SELECT id, owner_id FROM bases ORDER BY id").fetchall() == bases
            for name, state in before.items():
                assert os.path.exists(reg.db_path(name)), name
                assert reg.get(name).to_dict() == state, name
        finally:
            reg.close_all()

    def test_a_plain_backup_restores_without_a_key(self, tmp_path):
        before = _world()
        report = restore.restore_archive(_backup(secret=None), str(tmp_path / "r"))
        assert report["ok"] is True and report["encrypted"] is False
        assert sorted(report["bases_restored"]) == sorted(before)

    def test_sequences_carry_on_where_they_left_off(self, tmp_path):
        _world()
        con = get_registry().platform_con()
        last = con.execute("SELECT MAX(id) FROM actors").fetchone()[0]
        restore.restore_archive(_backup(), str(tmp_path / "r"), secret=KEY)
        reg = DBRegistry(str(tmp_path / "r"))
        try:
            new_id = pdb.create_actor(
                reg.platform_con(),
                kind="user",
                email="new@example.org",
                display_name="New",
                password_hash="x",
            )
            assert new_id > last
        finally:
            reg.close_all()

    def test_verify_only_loads_everything_and_writes_nothing(self, tmp_path, monkeypatch):
        before = _world()
        archive = _backup()
        monkeypatch.setattr(restore.tempfile, "tempdir", str(tmp_path))
        report = restore.restore_archive(archive, None, secret=KEY, verify_only=True)
        assert report["ok"] is True and report["verify_only"] is True and report["into"] is None
        assert sorted(report["bases_restored"]) == sorted(before)
        assert list(tmp_path.iterdir()) == [], "the working copy is removed"

    def test_an_archive_from_before_the_manifest(self, tmp_path):
        """Format 1: `bases/{name}/`, no manifest. The owner comes from
        the restored platform DB."""
        owner = _user_with_base("ada@example.org", "alpha", ("Tides are periodic.",))
        state = get_registry().get("alpha").to_dict()
        new = _backup(secret=None)
        work = tmp_path / "w"
        with tarfile.open(new) as tar:
            tar.extractall(work, filter="data")
        (root,) = work.iterdir()
        shutil.move(str(root / "bases" / str(owner) / "alpha"), str(root / "bases" / "alpha"))
        (root / "bases" / str(owner)).rmdir()
        (root / "manifest.json").unlink()
        old = tmp_path / "elenchus-20260901-090000.tar.gz"
        with tarfile.open(old, "w:gz") as tar:
            tar.add(root, arcname=root.name)

        report = restore.restore_archive(str(old), str(tmp_path / "r"))
        assert report["ok"] is True and report["format"] == 1
        reg = DBRegistry(str(tmp_path / "r"))
        try:
            assert reg.db_path("alpha").endswith(os.path.join("bases", str(owner), "alpha.duckdb"))
            assert reg.get("alpha").to_dict() == state
        finally:
            reg.close_all()


class TestRefusals:
    def test_never_over_existing_data(self, tmp_path):
        _world()
        archive = _backup()
        (tmp_path / "platform.duckdb").write_bytes(b"live data")
        with pytest.raises(restore.RestoreError, match="not empty"):
            restore.restore_archive(archive, str(tmp_path), secret=KEY)
        assert (tmp_path / "platform.duckdb").read_bytes() == b"live data"

    def test_an_encrypted_backup_without_the_key(self, tmp_path):
        _world()
        with pytest.raises(restore.RestoreError, match=backup_crypto.KEY_ENV):
            restore.restore_archive(_backup(), str(tmp_path / "r"))
        assert not (tmp_path / "r").exists(), "nothing half-made is left"

    def test_the_wrong_key(self, tmp_path):
        _world()
        empty = tmp_path / "r"
        empty.mkdir()
        with pytest.raises(restore.RestoreError, match="key is wrong"):
            restore.restore_archive(_backup(), str(empty), secret="another-long-enough-key!!")
        assert list(empty.iterdir()) == [], "an empty directory that existed stays, still empty"

    def test_a_damaged_archive(self, tmp_path):
        _world()
        archive = Path(_backup())
        archive.write_bytes(archive.read_bytes()[:-200])
        with pytest.raises(restore.RestoreError, match="damaged or cut short|key is wrong"):
            restore.restore_archive(str(archive), str(tmp_path / "r"), secret=KEY)

    def test_something_that_is_not_a_backup(self, tmp_path):
        junk = tmp_path / "elenchus-20270101-000000.tar.gz"
        with tarfile.open(junk, "w:gz") as tar:
            info = tarfile.TarInfo("notes.txt")
            info.size = 5
            tar.addfile(info, io.BytesIO(b"hello"))
        with pytest.raises(restore.RestoreError, match="not an Elenchus backup"):
            restore.restore_archive(str(junk), str(tmp_path / "r"))
        with pytest.raises(restore.RestoreError, match="no file"):
            restore.restore_archive(str(tmp_path / "missing.tar.gz"), str(tmp_path / "r"))

    def test_a_tar_entry_that_climbs_out(self, tmp_path):
        evil = tmp_path / "elenchus-20270101-000000.tar.gz"
        with tarfile.open(evil, "w:gz") as tar:
            info = tarfile.TarInfo("elenchus-x/../../escaped.txt")
            info.size = 4
            tar.addfile(info, io.BytesIO(b"oops"))
        with pytest.raises(restore.RestoreError, match="should not"):
            restore.restore_archive(str(evil), str(tmp_path / "r"))
        assert not (tmp_path / "escaped.txt").exists()

    @pytest.mark.parametrize("bad", ["../outside.duckdb", "/tmp/outside.duckdb", "bases/1/x.txt"])
    def test_a_manifest_that_points_outside(self, tmp_path, bad):
        """A plain archive is unauthenticated: its manifest is input."""
        _user_with_base("ada@example.org", "alpha")
        work = tmp_path / "w"
        with tarfile.open(_backup(secret=None)) as tar:
            tar.extractall(work, filter="data")
        (root,) = work.iterdir()
        manifest = json.loads((root / "manifest.json").read_text())
        manifest["bases"][0]["file"] = bad
        (root / "manifest.json").write_text(json.dumps(manifest))
        forged = tmp_path / "elenchus-20270101-000000.tar.gz"
        with tarfile.open(forged, "w:gz") as tar:
            tar.add(root, arcname=root.name)
        with pytest.raises(restore.RestoreError, match="unsafe"):
            restore.restore_archive(str(forged), str(tmp_path / "r"))
        assert not (tmp_path / "outside.duckdb").exists()
        assert not os.path.exists("/tmp/outside.duckdb")

    def test_a_dialectic_the_backup_missed_is_reported_not_hidden(self, tmp_path):
        _world()
        reg = get_registry()
        path = reg.db_path("beta")
        reg.remove("beta")
        os.remove(path)
        res = asyncio.run(backup.run(_data_dir, run_kind="manual"))
        assert res["outcome"] == "partial"
        report = restore.restore_archive(res["archive"], str(tmp_path / "r"))
        assert report["ok"] is False and report["bases_missing"] == ["beta"]
        assert sorted(report["bases_restored"]) == sorted(["alpha", ODD])
        assert "NOT IN ARCHIVE" in restore.render(report) and "NOT complete" in restore.render(
            report
        )

    def test_either_a_directory_or_verify_only(self, tmp_path):
        with pytest.raises(restore.RestoreError, match="either"):
            restore.restore_archive("x.tar.gz", None)
        with pytest.raises(restore.RestoreError, match="either"):
            restore.restore_archive("x.tar.gz", str(tmp_path / "r"), verify_only=True)


class TestCommand:
    def _args(self, **kw) -> argparse.Namespace:
        base = {
            "archive": None,
            "into": None,
            "verify_only": False,
            "key_file": None,
            "json": False,
        }
        return argparse.Namespace(**{**base, **kw})

    def test_key_from_a_file(self, tmp_path, capsys):
        _world()
        keyfile = tmp_path / "backup.key"
        keyfile.write_text(KEY + "\n")
        code = restore.run_cli(
            self._args(archive=_backup(), into=str(tmp_path / "r"), key_file=str(keyfile))
        )
        out = capsys.readouterr().out
        assert code == 0 and "Restored elenchus-" in out and "3 of 3 registered" in out
        assert "ready to be put in place" in out and KEY not in out

    def test_key_from_the_environment_and_json(self, tmp_path, capsys, monkeypatch):
        _world()
        monkeypatch.setenv(backup_crypto.KEY_ENV, KEY)
        code = restore.run_cli(self._args(archive=_backup(), verify_only=True, json=True))
        report = json.loads(capsys.readouterr().out)
        assert code == 0 and report["ok"] is True and report["verify_only"] is True

    def test_failures_are_a_sentence_and_a_nonzero_exit(self, tmp_path, capsys):
        _world()
        code = restore.run_cli(self._args(archive=_backup(), into=str(tmp_path / "r")))
        out = capsys.readouterr().out
        assert code == 1 and out.startswith("Restore failed:") and "Traceback" not in out

    def test_it_is_wired_into_the_elenchus_command(self, tmp_path, capsys, monkeypatch):
        _world()
        monkeypatch.setenv(backup_crypto.KEY_ENV, KEY)
        monkeypatch.setattr(sys, "argv", ["elenchus", "restore", _backup(), "--verify-only"])
        with pytest.raises(SystemExit) as exit_:
            main()
        assert exit_.value.code == 0
        assert "Everything in the archive loaded." in capsys.readouterr().out


def test_restore_needs_neither_the_server_nor_the_registry():
    """It is what runs on a fresh machine after the old one is gone."""
    import subprocess

    code = (
        "import sys; import elenchus.restore; "
        "bad = [m for m in ('elenchus.server', 'fastapi', 'elenchus.opponent') if m in sys.modules]; "
        "sys.exit(1 if bad else 0)"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_a_restored_file_is_a_plain_duckdb_database(tmp_path):
    _user_with_base("ada@example.org", "alpha", ("Tides are periodic.",))
    restore.restore_archive(_backup(), str(tmp_path / "r"), secret=KEY)
    (path,) = (tmp_path / "r" / "bases").rglob("*.duckdb")
    con = duckdb.connect(str(path), read_only=True)
    try:
        assert con.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 1
    finally:
        con.close()
