"""Tests for backup.py and the /api/admin/backup HTTP routes.

Exercise the in-process backup function directly, then test the HTTP
surface (admin-only, returns archive path, prunes correctly).
"""

import asyncio
import contextlib
import json
import os
import shutil
import tarfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# conftest.py sets ELENCHUS_DATA / ELENCHUS_API_KEY / BCRYPT_ROUNDS.
from elenchus import alerting, auth, backup, backup_crypto
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

_test_data_dir = os.environ["ELENCHUS_DATA"]
client = TestClient(app)


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "auth_sessions",
            "magic_links",
            "invites",
            "sessions",
            "bases",
            "actors",
            "backup_runs",
            "alerts",
        ):
            con.execute(f"DELETE FROM {table}")
    alerting.set_dispatcher_for_tests(None)
    for _name, handle in list(reg._handles.items()):
        with contextlib.suppress(Exception):
            handle.state.base.con.close()
    reg._handles.clear()
    client.cookies.clear()
    _wipe()
    yield
    client.cookies.clear()
    _wipe()


@pytest.fixture(autouse=True)
def _plain_environment(monkeypatch):
    """No key, no copy, the default retention — each test sets what it
    is about. The key derivation is made cheap; the format records the
    cost a file was written with, so nothing else changes."""
    for var in (backup_crypto.KEY_ENV, backup.COPY_ENV, backup.RETENTION_ENV, backup.AT_ENV):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(backup_crypto, "SCRYPT_LOG2_N", 10)


KEY = "a-long-enough-backup-key-for-tests"


def _run(**kw) -> dict:
    kw.setdefault("run_kind", "manual")
    return asyncio.run(backup.run(_test_data_dir, **kw))


def _runs() -> list[dict]:
    return backup.recent_runs(get_registry().platform_con(), 50)


def _alerts() -> list[str]:
    return [a["category"] for a in alerting.list_alerts(get_registry().platform_con())]


def _wipe():
    for root, _dirs, files in os.walk(_test_data_dir):
        for f in files:
            if f.endswith(".duckdb") and f != "platform.duckdb":
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(root, f))
    for sub in ("bases", "backups"):
        path = os.path.join(_test_data_dir, sub)
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)


def _create_admin(email="admin@example.com") -> dict:
    con = get_registry().platform_con()
    actor_id = pdb.create_actor(
        con,
        kind="admin",
        email=email,
        display_name="Admin",
        password_hash=auth.hash_password("admin-pw"),
    )
    token = auth.create_session(actor_id)
    client.cookies.set(auth.SESSION_COOKIE, token)
    return {"id": actor_id, "email": email, "password": "admin-pw"}


def _create_user_with_base(email: str, base_name: str) -> dict:
    """Create a non-admin user, log them in, create a base, return their info."""
    con = get_registry().platform_con()
    user_id = pdb.create_actor(
        con,
        kind="user",
        email=email,
        display_name=email.split("@")[0],
        password_hash=auth.hash_password("pw"),
    )
    # Use the API to create the base under this user.
    client.cookies.clear()
    token = auth.create_session(user_id)
    client.cookies.set(auth.SESSION_COOKIE, token)
    r = client.post("/api/dialectics", json={"name": base_name, "topic": base_name})
    assert r.status_code == 200, r.text
    return {"id": user_id, "email": email, "base_name": base_name}


class TestMakeBackup:
    def test_returns_archive_path_with_no_bases(self):
        _create_admin()
        result = backup.make_backup(_test_data_dir)
        assert os.path.exists(result["archive"])
        assert result["archive"].endswith(".tar.gz")
        assert result["bases_dumped"] == []
        assert result["bases_failed"] == []

    def test_archive_contains_platform_dump(self):
        _create_admin()
        result = backup.make_backup(_test_data_dir)
        with tarfile.open(result["archive"]) as tar:
            names = tar.getnames()
        # DuckDB EXPORT DATABASE writes schema.sql + load.sql + (optionally) tables.
        assert any(n.endswith("platform/schema.sql") for n in names), names
        assert any(n.endswith("platform/load.sql") for n in names), names

    def test_includes_each_registered_base(self):
        _create_user_with_base("u1@example.com", "alpha")
        _create_user_with_base("u2@example.com", "beta")
        _create_admin()  # switch back so backup has admin context (not required but mirrors prod)

        result = backup.make_backup(_test_data_dir)
        assert set(result["bases_dumped"]) == {"alpha", "beta"}
        with tarfile.open(result["archive"]) as tar:
            names = tar.getnames()
        # Each dump sits under the base's own file path: bases/{owner}/{stem}/.
        assert any(n.endswith("/alpha/schema.sql") and "/bases/" in n for n in names), names
        assert any(n.endswith("/beta/schema.sql") and "/bases/" in n for n in names), names

    def test_staging_directory_is_cleaned_up(self):
        _create_admin()
        backup.make_backup(_test_data_dir)
        backups_dir = os.path.join(_test_data_dir, "backups")
        leftovers = [d for d in os.listdir(backups_dir) if d.startswith(".staging-")]
        assert leftovers == [], f"staging dir should be removed: {leftovers}"

    def test_custom_output_dir(self, tmp_path):
        _create_admin()
        out = str(tmp_path / "custom-backups")
        result = backup.make_backup(_test_data_dir, output_dir=out)
        assert result["archive"].startswith(out)


class TestListAndPrune:
    def test_list_backups_sorted_newest_first(self, tmp_path):
        out = str(tmp_path)
        # Touch three fake archives with different timestamps in the name.
        for name in (
            "elenchus-20250101-000000.tar.gz",
            "elenchus-20250201-000000.tar.gz",
            "elenchus-20250115-000000.tar.gz",
        ):
            open(os.path.join(out, name), "w").close()
        # Also drop a non-archive file that should be ignored.
        open(os.path.join(out, "not-a-backup.txt"), "w").close()

        archives = backup.list_backups(out)
        assert [os.path.basename(a) for a in archives] == [
            "elenchus-20250201-000000.tar.gz",
            "elenchus-20250115-000000.tar.gz",
            "elenchus-20250101-000000.tar.gz",
        ]

    def test_prune_removes_oldest_beyond_keep(self, tmp_path):
        out = str(tmp_path)
        names = [
            "elenchus-20250101-000000.tar.gz",
            "elenchus-20250201-000000.tar.gz",
            "elenchus-20250301-000000.tar.gz",
            "elenchus-20250401-000000.tar.gz",
        ]
        for name in names:
            open(os.path.join(out, name), "w").close()

        removed = backup.prune_backups(out, keep=2)
        assert {os.path.basename(r) for r in removed} == {
            "elenchus-20250101-000000.tar.gz",
            "elenchus-20250201-000000.tar.gz",
        }
        remaining = {os.path.basename(a) for a in backup.list_backups(out)}
        assert remaining == {
            "elenchus-20250301-000000.tar.gz",
            "elenchus-20250401-000000.tar.gz",
        }

    def test_prune_keep_zero_removes_all(self, tmp_path):
        out = str(tmp_path)
        for i in range(3):
            open(os.path.join(out, f"elenchus-2025010{i}-000000.tar.gz"), "w").close()
        removed = backup.prune_backups(out, keep=0)
        assert len(removed) == 3
        assert backup.list_backups(out) == []

    def test_prune_negative_keep_raises(self, tmp_path):
        with pytest.raises(ValueError):
            backup.prune_backups(str(tmp_path), keep=-1)


class TestBackupHttpRoutes:
    def test_post_backup_admin_only(self):
        # No auth at all.
        r = client.post("/api/admin/backup", json={})
        assert r.status_code == 401

        # Logged in as a non-admin user.
        _create_user_with_base("u@example.com", "x")
        r = client.post("/api/admin/backup", json={})
        assert r.status_code == 403

    def test_admin_can_trigger_backup(self):
        _create_admin()
        r = client.post("/api/admin/backup", json={})
        assert r.status_code == 200, r.text
        data = r.json()
        assert os.path.exists(data["archive"])
        assert data["bases_dumped"] == []
        assert data["bases_failed"] == []

    def test_backup_with_retention(self):
        _create_admin()
        # Pre-seed older fake archives so the prune step has something to drop.
        out = os.path.join(_test_data_dir, "backups")
        os.makedirs(out, exist_ok=True)
        for name in (
            "elenchus-19990101-000000.tar.gz",
            "elenchus-19990201-000000.tar.gz",
        ):
            open(os.path.join(out, name), "w").close()

        r = client.post("/api/admin/backup", json={"keep": 1})
        assert r.status_code == 200, r.text
        data = r.json()
        # At most one archive remains (the one we just made).
        archives = backup.list_backups(out)
        assert len(archives) == 1
        # Both pre-seeded archives were pruned (and not the freshly made one).
        pruned_names = {os.path.basename(p) for p in data["pruned"]}
        assert "elenchus-19990101-000000.tar.gz" in pruned_names
        assert "elenchus-19990201-000000.tar.gz" in pruned_names

    def test_list_backups_admin_only(self):
        r = client.get("/api/admin/backup")
        assert r.status_code == 401

        _create_admin()
        # Make one backup so the list isn't empty.
        client.post("/api/admin/backup", json={})
        r = client.get("/api/admin/backup")
        assert r.status_code == 200
        data = r.json()
        assert len(data["backups"]) >= 1
        assert data["output_dir"].endswith("backups")


class TestArchiveLayout:
    def test_manifest_says_what_is_where(self):
        owner = _create_user_with_base("u1@example.com", "alpha")
        _create_admin()
        result = backup.make_backup(_test_data_dir)
        with tarfile.open(result["archive"]) as tar:
            root = tar.getnames()[0]
            manifest = json.load(tar.extractfile(f"{root}/manifest.json"))
        assert manifest["format"] == backup.MANIFEST_FORMAT
        assert manifest["platform_schema"] >= 27 and manifest["duckdb"]
        assert manifest["bases"] == [
            {
                "id": "alpha",
                "owner_id": owner["id"],
                "file": f"bases/{owner['id']}/alpha.duckdb",
                "dump": f"bases/{owner['id']}/alpha",
            }
        ]
        assert manifest["bases_failed"] == []

    def test_every_dump_in_a_backup_loads_with_stock_duckdb(self, tmp_path):
        """The documented way back is `IMPORT DATABASE`; until 0.15.0 it
        failed on every dialectic (duckdb_dump.py says why)."""
        import duckdb

        _create_user_with_base("u1@example.com", "alpha")
        _create_admin()
        with tarfile.open(backup.make_backup(_test_data_dir)["archive"]) as tar:
            tar.extractall(tmp_path / "x", filter="data")
        schemas = sorted((tmp_path / "x").rglob("schema.sql"))
        assert len(schemas) == 2, "the platform's and the dialectic's"
        for i, schema in enumerate(schemas):
            con = duckdb.connect(str(tmp_path / f"back{i}.duckdb"))
            try:
                con.execute(f"IMPORT DATABASE '{schema.parent}'")
            finally:
                con.close()

    @pytest.mark.parametrize("name", ["../../escaped", "/tmp/elenchus-escape-test", ".."])
    def test_a_name_cannot_steer_where_the_dump_is_written(self, name, tmp_path):
        """Until 0.15.0 the dump directory was built from the name as
        typed, so these wrote outside the staging directory."""
        owner = _create_user_with_base("u1@example.com", name)
        _create_admin()
        out = tmp_path / "deep" / "er" / "backups"
        result = backup.make_backup(_test_data_dir, output_dir=str(out))
        assert result["bases_dumped"] == [name] and result["bases_failed"] == []
        # Nothing but the archive, anywhere under the directory we own.
        assert [p.name for p in out.iterdir()] == [os.path.basename(result["archive"])]
        assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == [
            os.path.basename(result["archive"])
        ]
        assert not os.path.exists("/tmp/elenchus-escape-test")
        with tarfile.open(result["archive"]) as tar:
            names = tar.getnames()
        prefix = f"{names[0]}/bases/{owner['id']}/"
        dumps = [n for n in names if n.endswith("/schema.sql") and "/bases/" in n]
        assert len(dumps) == 1 and dumps[0].startswith(prefix)
        assert ".." not in dumps[0]

    def test_two_backups_in_one_second_get_different_names(self):
        _create_admin()
        a = backup.make_backup(_test_data_dir)
        b = backup.make_backup(_test_data_dir)
        assert a["archive"] != b["archive"]
        assert len(backup.list_backups(os.path.join(_test_data_dir, "backups"))) == 2

    def test_the_name_carries_utc(self):
        _create_admin()
        made = backup.archive_time(backup.make_backup(_test_data_dir)["archive"])
        assert abs((backup.now_utc() - made).total_seconds()) < 60


class TestEncryptedBackup:
    def test_with_a_key_the_archive_is_ciphertext_and_no_plain_copy_remains(self):
        _create_user_with_base("u1@example.com", "alpha")
        _create_admin()
        result = backup.make_backup(_test_data_dir, secret=KEY)
        assert result["encrypted"] is True and result["archive"].endswith(".tar.gz.enc")
        assert backup_crypto.is_encrypted(result["archive"])
        assert not tarfile.is_tarfile(result["archive"])
        backups_dir = os.path.join(_test_data_dir, "backups")
        assert os.listdir(backups_dir) == [os.path.basename(result["archive"])]
        blob = Path(result["archive"]).read_bytes()
        assert b"u1@example.com" not in blob and b"schema.sql" not in blob
        assert result["size_bytes"] == len(blob) and len(result["sha256"]) == 64
        assert os.stat(result["archive"]).st_mode & 0o777 == 0o600

    def test_it_decrypts_to_the_same_archive_a_plain_backup_would_be(self, tmp_path):
        _create_user_with_base("u1@example.com", "alpha")
        _create_admin()
        result = backup.make_backup(_test_data_dir, secret=KEY)
        plain = str(tmp_path / "back.tar.gz")
        backup_crypto.decrypt_file(result["archive"], plain, KEY)
        with tarfile.open(plain) as tar:
            names = tar.getnames()
        assert any(n.endswith("platform/schema.sql") for n in names)
        assert any(n.endswith("/alpha/schema.sql") for n in names)

    def test_both_kinds_are_listed_newest_first(self, tmp_path):
        out = str(tmp_path)
        for name in (
            "elenchus-20260101-000000.tar.gz",
            "elenchus-20260103-000000.tar.gz.enc",
            "elenchus-20260102-000000.tar.gz.enc",
            "elenchus-20260102-000000.tar.gz.enc.part",
            "elenchus-notes.tar.gz",
            "pre-0.14.3-20261108T034454Z.tar.gz",
        ):
            open(os.path.join(out, name), "w").close()
        assert [os.path.basename(a) for a in backup.list_backups(out)] == [
            "elenchus-20260103-000000.tar.gz.enc",
            "elenchus-20260102-000000.tar.gz.enc",
            "elenchus-20260101-000000.tar.gz",
        ]


class TestPruneByAge:
    def _seed(self, out, now, ages):
        names = []
        for days in ages:
            ts = (now - timedelta(days=days)).strftime("%Y%m%d-%H%M%S")
            names.append(f"elenchus-{ts}.tar.gz.enc")
            open(os.path.join(out, names[-1]), "w").close()
        return names

    def test_older_than_the_period_goes_newer_stays(self, tmp_path):
        now = datetime(2027, 3, 10, 9, 0, 0)
        names = self._seed(str(tmp_path), now, [0, 1, 13, 15, 40])
        removed = backup.prune_by_age(str(tmp_path), 14, now=now)
        assert {os.path.basename(r) for r in removed} == set(names[3:])
        assert {os.path.basename(a) for a in backup.list_backups(str(tmp_path))} == set(names[:3])

    def test_the_newest_is_kept_however_old(self, tmp_path):
        """A schedule that has stopped must not delete the last backup."""
        now = datetime(2027, 3, 10, 9, 0, 0)
        names = self._seed(str(tmp_path), now, [30, 45, 60])
        backup.prune_by_age(str(tmp_path), 14, now=now)
        assert [os.path.basename(a) for a in backup.list_backups(str(tmp_path))] == [names[0]]

    def test_zero_days_keeps_everything(self, tmp_path):
        now = datetime(2027, 3, 10, 9, 0, 0)
        self._seed(str(tmp_path), now, [0, 100, 1000])
        assert backup.prune_by_age(str(tmp_path), 0, now=now) == []

    def test_other_files_are_never_touched(self, tmp_path):
        now = datetime(2027, 3, 10, 9, 0, 0)
        self._seed(str(tmp_path), now, [0, 100])
        for other in ("pre-0.14.3-20200101T000000Z.tar.gz", "notes.txt", "elenchus-old.tar.gz"):
            open(tmp_path / other, "w").close()
        backup.prune_by_age(str(tmp_path), 14, now=now)
        assert len(list(tmp_path.iterdir())) == 4


class TestPolicy:
    def test_defaults(self):
        pol = backup.policy()
        assert (pol.at.hour, pol.at.minute) == (9, 0)
        assert pol.retention_days == 14 and pol.copy_dir is None

    def test_settings(self, monkeypatch):
        monkeypatch.setenv(backup.AT_ENV, "3:30")
        monkeypatch.setenv(backup.RETENTION_ENV, "30")
        monkeypatch.setenv(backup.COPY_ENV, " /mnt/uva-storage/elenchus ")
        pol = backup.policy()
        assert (pol.at.hour, pol.at.minute) == (3, 30)
        assert pol.retention_days == 30 and pol.copy_dir == "/mnt/uva-storage/elenchus"

    @pytest.mark.parametrize("off", ["off", "OFF", "none", "never"])
    def test_the_schedule_can_be_turned_off(self, monkeypatch, off):
        monkeypatch.setenv(backup.AT_ENV, off)
        assert backup.policy().at is None

    def test_nonsense_falls_back_to_the_default_and_says_so(self, monkeypatch, caplog):
        monkeypatch.setenv(backup.AT_ENV, "25:99")
        monkeypatch.setenv(backup.RETENTION_ENV, "a fortnight")
        with caplog.at_level("WARNING", logger="elenchus.backup"):
            pol = backup.policy()
        assert (pol.at.hour, pol.retention_days) == (9, 14)
        assert backup.AT_ENV in caplog.text and backup.RETENTION_ENV in caplog.text

    def test_slot_before(self):
        at = backup.policy().at
        assert backup.slot_before(datetime(2027, 3, 10, 9, 0), at) == datetime(2027, 3, 10, 9, 0)
        assert backup.slot_before(datetime(2027, 3, 10, 8, 59), at) == datetime(2027, 3, 9, 9, 0)


class TestSyncCopy:
    def _local(self, tmp_path, names):
        local = tmp_path / "local"
        local.mkdir()
        for n in names:
            (local / n).write_bytes(os.urandom(2000))
        return str(local)

    def test_not_configured(self, tmp_path):
        assert backup.sync_copy(str(tmp_path), None)["outcome"] == "not_configured"

    def test_every_missing_encrypted_archive_is_copied_and_matches(self, tmp_path):
        local = self._local(
            tmp_path,
            ["elenchus-20270301-090000.tar.gz.enc", "elenchus-20270302-090000.tar.gz.enc"],
        )
        copy = tmp_path / "copy"
        copy.mkdir()
        out = backup.sync_copy(local, str(copy))
        assert out["outcome"] == "copied" and len(out["copied"]) == 2
        for n in out["copied"]:
            assert (copy / n).read_bytes() == Path(local, n).read_bytes()
        assert [p.name for p in copy.iterdir() if p.name.endswith(".part")] == []
        again = backup.sync_copy(local, str(copy))
        assert again["outcome"] == "up_to_date" and again["copied"] == []

    def test_a_day_the_storage_was_away_heals_at_the_next_run(self, tmp_path):
        local = self._local(tmp_path, ["elenchus-20270301-090000.tar.gz.enc"])
        gone = tmp_path / "not-mounted"
        failed = backup.sync_copy(local, str(gone))
        assert failed["outcome"] == "failed" and "mounted" in failed["detail"]
        assert not gone.exists(), "a missing mount point must never be created"
        Path(local, "elenchus-20270302-090000.tar.gz.enc").write_bytes(b"x" * 50)
        gone.mkdir()
        healed = backup.sync_copy(local, str(gone))
        assert healed["outcome"] == "copied" and len(healed["copied"]) == 2

    def test_a_plain_archive_never_leaves(self, tmp_path):
        local = self._local(
            tmp_path, ["elenchus-20270301-090000.tar.gz.enc", "elenchus-20270302-090000.tar.gz"]
        )
        copy = tmp_path / "copy"
        copy.mkdir()
        out = backup.sync_copy(local, str(copy))
        assert out["outcome"] == "refused_unencrypted"
        assert [p.name for p in copy.iterdir()] == ["elenchus-20270301-090000.tar.gz.enc"]

    def test_a_half_written_copy_is_replaced(self, tmp_path):
        local = self._local(tmp_path, ["elenchus-20270301-090000.tar.gz.enc"])
        copy = tmp_path / "copy"
        copy.mkdir()
        (copy / "elenchus-20270301-090000.tar.gz.enc").write_bytes(b"short")
        (copy / "elenchus-20270228-090000.tar.gz.enc.part").write_bytes(b"left over")
        out = backup.sync_copy(local, str(copy))
        assert out["copied"] == ["elenchus-20270301-090000.tar.gz.enc"]
        assert [p.name for p in copy.iterdir()] == ["elenchus-20270301-090000.tar.gz.enc"]
        assert (copy / out["copied"][0]).stat().st_size == 2000

    def test_same_disk_is_reported(self, tmp_path):
        local = self._local(tmp_path, ["elenchus-20270301-090000.tar.gz.enc"])
        copy = tmp_path / "copy"
        copy.mkdir()
        assert backup.sync_copy(local, str(copy))["separate"] is False


class TestRun:
    """The whole pipeline, as the route and the scheduler call it."""

    def test_a_plain_run_is_recorded(self):
        admin = _create_admin()
        _create_user_with_base("u1@example.com", "alpha")
        res = _run(actor_id=admin["id"])
        assert res["outcome"] == "ok" and res["encrypted"] is False
        assert res["copy"]["outcome"] == "not_configured"
        (row,) = _runs()
        assert row["run_kind"] == "manual" and row["actor_id"] == admin["id"]
        assert row["outcome"] == "ok" and row["encrypted"] is False
        assert row["archive"] == os.path.basename(res["archive"]), "a name, never a path"
        assert row["sha256"] == res["sha256"] and row["size_bytes"] == res["size_bytes"]
        assert row["bases_dumped"] == 1 and row["bases_failed"] == 0
        assert row["duration_ms"] >= 0 and row["finished_at"] >= row["started_at"]
        assert _alerts() == []

    def test_encrypted_copied_and_pruned_in_both_places(self, monkeypatch, tmp_path):
        _create_admin()
        copy = tmp_path / "uva-storage"
        copy.mkdir()
        local = os.path.join(_test_data_dir, "backups")
        os.makedirs(local, exist_ok=True)
        old = "elenchus-20200101-090000.tar.gz.enc"
        older = "elenchus-20191231-090000.tar.gz.enc"
        for d in (local, str(copy)):
            for n in (old, older):
                Path(d, n).write_bytes(b"old")
        monkeypatch.setenv(backup_crypto.KEY_ENV, KEY)
        monkeypatch.setenv(backup.COPY_ENV, str(copy))
        res = _run(run_kind="scheduled")
        name = os.path.basename(res["archive"])
        assert res["outcome"] == "ok" and res["encrypted"] is True
        assert res["copy"]["outcome"] == "copied" and res["copy"]["copied"] == [name]
        assert os.listdir(local) == [name]
        assert [p.name for p in copy.iterdir()] == [name]
        assert (copy / name).read_bytes() == Path(res["archive"]).read_bytes()
        (row,) = _runs()
        assert (row["run_kind"], row["actor_id"], row["copy_outcome"]) == (
            "scheduled",
            None,
            "copied",
        )
        assert (row["pruned_local"], row["pruned_copy"]) == (2, 2)
        # The only complaint: in a test the "other storage" is the same disk.
        assert _alerts() == ["backup.copy_same_disk"]

    def test_a_copy_place_without_a_key_copies_nothing_and_says_so(self, monkeypatch, tmp_path):
        _create_admin()
        copy = tmp_path / "uva-storage"
        copy.mkdir()
        monkeypatch.setenv(backup.COPY_ENV, str(copy))
        res = _run()
        assert res["outcome"] == "ok" and res["copy"]["outcome"] == "refused_unencrypted"
        assert list(copy.iterdir()) == []
        assert _alerts() == ["backup.copy_refused"]

    def test_an_unreachable_copy_place_does_not_fail_the_backup(self, monkeypatch, tmp_path):
        _create_admin()
        monkeypatch.setenv(backup_crypto.KEY_ENV, KEY)
        monkeypatch.setenv(backup.COPY_ENV, str(tmp_path / "not-mounted"))
        res = _run()
        assert res["outcome"] == "ok" and os.path.exists(res["archive"])
        assert res["copy"]["outcome"] == "failed"
        assert _runs()[0]["copy_outcome"] == "failed"
        assert _alerts() == ["backup.copy_failed"]

    def test_a_key_that_is_too_short_fails_the_run_and_writes_no_archive(self, monkeypatch):
        _create_admin()
        monkeypatch.setenv(backup_crypto.KEY_ENV, "hunter2")
        res = _run()
        assert res["outcome"] == "failed" and backup_crypto.KEY_ENV in res["error"]
        assert backup.list_backups(os.path.join(_test_data_dir, "backups")) == []
        (row,) = _runs()
        assert (
            row["outcome"] == "failed" and row["archive"] is None and "hunter2" not in row["error"]
        )
        assert _alerts() == ["backup.failed"]

    def test_a_key_that_is_a_pasted_command_fails_the_run_too(self, monkeypatch):
        _create_admin()
        monkeypatch.setenv(backup_crypto.KEY_ENV, "$(openssl rand -base64 36)")
        res = _run()
        assert res["outcome"] == "failed" and "not its output" in res["error"]
        assert backup.list_backups(os.path.join(_test_data_dir, "backups")) == []
        assert _alerts() == ["backup.failed"]

    def test_a_dialectic_that_cannot_be_dumped_makes_the_run_partial(self):
        _create_user_with_base("u1@example.com", "alpha")
        _create_user_with_base("u2@example.com", "beta")
        _create_admin()
        reg = get_registry()
        path = reg.db_path("beta")
        reg.remove("beta")
        os.remove(path)
        res = _run()
        assert res["outcome"] == "partial" and res["bases_dumped"] == ["alpha"]
        assert [f["id"] for f in res["bases_failed"]] == ["beta"]
        assert os.path.exists(res["archive"])
        assert _alerts() == ["backup.partial"]

    def test_one_at_a_time(self):
        _create_admin()
        assert backup._RUN_LOCK.acquire(blocking=False)
        try:
            with pytest.raises(backup.BackupBusy):
                _run()
        finally:
            backup._RUN_LOCK.release()
        assert _runs() == []
        assert _run()["outcome"] == "ok"

    def test_a_dump_waits_for_the_base_lock(self):
        """A backup must not begin dumping a base inside a turn's
        transaction: it takes the lock the turn holds."""
        _create_user_with_base("u1@example.com", "alpha")
        _create_admin()
        order: list[str] = []

        async def scenario():
            with get_registry().hold("alpha") as handle:
                await handle.lock.acquire()
                task = asyncio.create_task(backup.run(_test_data_dir, run_kind="manual"))
                await asyncio.sleep(0.3)
                order.append("turn finished" if not task.done() else "backup finished first")
                handle.lock.release()
                res = await task
                order.append("backup finished")
                return res

        res = asyncio.run(scenario())
        assert order == ["turn finished", "backup finished"]
        assert res["outcome"] == "ok" and res["bases_dumped"] == ["alpha"]

    def test_the_legacy_options_still_work(self, tmp_path, monkeypatch):
        _create_admin()
        copy = tmp_path / "copy"
        copy.mkdir()
        monkeypatch.setenv(backup_crypto.KEY_ENV, KEY)
        monkeypatch.setenv(backup.COPY_ENV, str(copy))
        out = tmp_path / "elsewhere"
        res = _run(output_dir=str(out), keep=1)
        assert res["archive"].startswith(str(out)) and res["encrypted"] is True
        assert res["copy"]["outcome"] == "not_configured" and list(copy.iterdir()) == []


class TestRouteAndStatus:
    def test_the_route_reports_encryption_and_copy(self, monkeypatch, tmp_path):
        _create_admin()
        copy = tmp_path / "copy"
        copy.mkdir()
        monkeypatch.setenv(backup_crypto.KEY_ENV, KEY)
        monkeypatch.setenv(backup.COPY_ENV, str(copy))
        r = client.post("/api/admin/backup", json={})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["encrypted"] is True and data["archive"].endswith(".tar.gz.enc")
        assert data["copy"]["outcome"] == "copied" and data["outcome"] == "ok"
        assert KEY not in r.text

    def test_a_failed_backup_is_a_500_with_a_message(self, monkeypatch):
        _create_admin()
        monkeypatch.setenv(backup_crypto.KEY_ENV, "short")
        r = client.post("/api/admin/backup", json={})
        assert r.status_code == 500
        assert r.json()["detail"]["error"] == "backup_failed"
        assert "at least 20" in r.json()["detail"]["user_message"]

    def test_a_second_backup_while_one_runs_is_a_409(self):
        _create_admin()
        assert backup._RUN_LOCK.acquire(blocking=False)
        try:
            r = client.post("/api/admin/backup", json={})
        finally:
            backup._RUN_LOCK.release()
        assert r.status_code == 409 and r.json()["detail"]["error"] == "backup_running"

    def test_the_system_tab_sees_the_whole_picture(self, monkeypatch, tmp_path):
        _create_admin()
        s = client.get("/api/admin/system").json()["backup"]
        assert s["schedule"]["enabled"] is True and s["schedule"]["at_utc"] == "09:00"
        assert s["key"] == {"configured": False, "problem": None}
        assert s["copy"] == {"configured": False, "dir": None}
        assert s["retention_days"] == 14 and s["runs"] == [] and s["last_ok"] is None

        copy = tmp_path / "copy"
        copy.mkdir()
        monkeypatch.setenv(backup_crypto.KEY_ENV, KEY)
        monkeypatch.setenv(backup.COPY_ENV, str(copy))
        monkeypatch.setenv(backup.RETENTION_ENV, "30")
        monkeypatch.setenv(backup.AT_ENV, "off")
        assert client.post("/api/admin/backup", json={}).status_code == 200
        raw = client.get("/api/admin/system").text
        s = json.loads(raw)["backup"]
        assert s["schedule"] == {
            "enabled": False,
            "at_utc": None,
            "next_utc": None,
            "overdue": False,
            "due_now": False,
            "session_waiting": False,
            "session_overdue": False,
        }
        assert s["key"]["configured"] is True and KEY not in raw
        assert s["copy"]["reachable"] is True and s["copy"]["archives"] == 1
        assert s["copy"]["separate"] is False and s["copy"]["newest"].endswith(".tar.gz.enc")
        assert s["local"]["archives"] == 1 and s["local"]["newest_encrypted"] is True
        assert s["retention_days"] == 30
        assert [r["outcome"] for r in s["runs"]] == ["ok"] and s["last_ok"]["encrypted"] is True
        assert "started_raw" not in s["runs"][0]

    def test_overdue_is_computed_from_the_runs(self):
        _create_admin()
        con = get_registry().platform_con()
        now = datetime(2027, 3, 10, 12, 0, 0)  # three hours after the 09:00 slot
        assert backup.status(_test_data_dir, con, now=now)["schedule"]["overdue"] is True
        soon = datetime(2027, 3, 10, 9, 30, 0)
        s = backup.status(_test_data_dir, con, now=soon)["schedule"]
        assert (s["overdue"], s["due_now"]) == (False, True)
        assert s["next_utc"] == "2027-03-10T09:00:00Z"
        # A server that has only just come up owes the backup; it is not late yet.
        just_up = backup.status(_test_data_dir, con, now=now, up_since=now - timedelta(minutes=3))
        assert (just_up["schedule"]["overdue"], just_up["schedule"]["due_now"]) == (False, True)
        long_up = backup.status(_test_data_dir, con, now=now, up_since=now - timedelta(hours=2))
        assert (long_up["schedule"]["overdue"], long_up["schedule"]["due_now"]) == (True, False)
        backup.record_run(
            con,
            {
                "started_at": datetime(2027, 3, 10, 9, 2, 0),
                "run_kind": "scheduled",
                "outcome": "ok",
            },
        )
        s = backup.status(_test_data_dir, con, now=now)["schedule"]
        assert (s["overdue"], s["due_now"]) == (False, False)
        assert s["next_utc"] == "2027-03-11T09:00:00Z"


class TestBackupRunsTable:
    """Platform migration 0027."""

    def test_shape(self):
        con = get_registry().platform_con()
        cols = {
            r[0]: r[1]
            for r in con.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_name = 'backup_runs'"
            ).fetchall()
        }
        assert cols == {
            "id": "INTEGER",
            "started_at": "TIMESTAMP",
            "finished_at": "TIMESTAMP",
            "run_kind": "VARCHAR",
            "actor_id": "INTEGER",
            "outcome": "VARCHAR",
            "archive": "VARCHAR",
            "size_bytes": "BIGINT",
            "sha256": "VARCHAR",
            "encrypted": "BOOLEAN",
            "bases_dumped": "INTEGER",
            "bases_failed": "INTEGER",
            "copy_outcome": "VARCHAR",
            "copy_detail": "VARCHAR",
            "pruned_local": "INTEGER",
            "pruned_copy": "INTEGER",
            "duration_ms": "BIGINT",
            "error": "VARCHAR",
        }
        version = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
        assert int(version) >= 27

    @pytest.mark.parametrize(
        "row",
        [
            {"run_kind": "cron", "outcome": "ok"},
            {"run_kind": "manual", "outcome": "fine"},
        ],
    )
    def test_only_the_known_kinds_and_outcomes(self, row):
        import duckdb

        with pytest.raises(duckdb.Error):
            backup.record_run(
                get_registry().platform_con(), {"started_at": backup.now_utc(), **row}
            )

    def test_newest_first_and_since(self):
        con = get_registry().platform_con()
        for day in (1, 2, 3):
            backup.record_run(
                con,
                {
                    "started_at": datetime(2027, 3, day, 9, 0),
                    "run_kind": "scheduled",
                    "outcome": "ok",
                },
            )
        assert [r["started_at"] for r in backup.recent_runs(con, 2)] == [
            "2027-03-03T09:00:00Z",
            "2027-03-02T09:00:00Z",
        ]
        assert len(backup.recent_runs(con, 10, since=datetime(2027, 3, 2, 9, 0))) == 2
