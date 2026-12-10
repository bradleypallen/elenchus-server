"""Tests for runtime LLM settings: admin-gating, server-side persistence,
and at-rest encryption of the API key (secretbox)."""

import contextlib
import os
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from elenchus import auth, secretbox, server
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

client = TestClient(app)
_test_data_dir = os.environ["ELENCHUS_DATA"]

_LLM_KEYS = (server._S_MODEL, server._S_BASE_URL, server._S_PROTOCOL, server._S_API_KEY_ENC)
_MASTER = "test-master-key-do-not-use-in-prod"


@pytest.fixture(autouse=True)
def _clean():
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in ("auth_sessions", "magic_links", "invites", "sessions", "bases", "actors"):
            con.execute(f"DELETE FROM {table}")
        for k in _LLM_KEYS:
            con.execute("DELETE FROM platform_settings WHERE key = ?", [k])
    for _name, handle in list(reg._handles.items()):
        with contextlib.suppress(Exception):
            handle.state.base.con.close()
    reg._handles.clear()
    client.cookies.clear()
    yield
    client.cookies.clear()
    with reg.platform_lock:
        for k in _LLM_KEYS:
            con.execute("DELETE FROM platform_settings WHERE key = ?", [k])


def _login(kind: str, email: str) -> int:
    con = get_registry().platform_con()
    actor_id = pdb.create_actor(
        con,
        kind=kind,
        email=email,
        display_name=email.split("@")[0],
        password_hash=auth.hash_password("pw"),
    )
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(actor_id))
    return actor_id


# ── secretbox ──


def test_secretbox_roundtrip(monkeypatch):
    monkeypatch.setenv("ELENCHUS_SECRET_KEY", _MASTER)
    assert secretbox.is_available()
    token = secretbox.encrypt("sk-ant-secret")
    assert token != "sk-ant-secret"  # actually encrypted
    assert secretbox.decrypt(token) == "sk-ant-secret"


def test_secretbox_unavailable_without_master_key(monkeypatch):
    monkeypatch.delenv("ELENCHUS_SECRET_KEY", raising=False)
    assert not secretbox.is_available()
    assert secretbox.decrypt("anything") is None
    with pytest.raises(RuntimeError):
        secretbox.encrypt("x")


# The PoC recipe once wrote `ELENCHUS_SECRET_KEY=$(openssl rand -base64 36)`
# inside a quoted heredoc, so the env file held those characters and not a
# key (deploy/manual-poc.md, fixed 2026-12-10). The server now says so.
_RECIPE_LITERAL = "$(openssl rand -base64 36)"


@pytest.mark.parametrize(
    "value",
    [
        _RECIPE_LITERAL,
        "  $(openssl rand -base64 36)\n",
        "`openssl rand -base64 36`",
        "$(head -c 32 /dev/urandom | base64)",
    ],
)
def test_a_key_that_is_the_text_of_a_command_is_recognised(value):
    assert secretbox.looks_unexpanded(value)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "kq3V0m1n8Yw2Zc5Rr7Tt9Uu1Ii3Oo5Pp7Aa9Ss1Dd3Ff5Gg7H+/=",
        "a passphrase with $(parentheses) in the middle of it",
        "$(unfinished",
        "correct horse battery staple",
    ],
)
def test_an_ordinary_key_is_not_mistaken_for_one(value):
    assert not secretbox.looks_unexpanded(value)


def test_every_generated_key_passes():
    import base64
    import os

    for _ in range(200):
        key = base64.b64encode(os.urandom(36)).decode()
        assert not secretbox.looks_unexpanded(key)


def test_key_problem_names_the_fault_and_never_the_key(monkeypatch):
    monkeypatch.setenv("ELENCHUS_SECRET_KEY", "a-perfectly-good-master-key-0123456789")
    assert secretbox.key_problem() is None
    monkeypatch.delenv("ELENCHUS_SECRET_KEY")
    assert secretbox.key_problem() is None  # running without one is supported
    monkeypatch.setenv("ELENCHUS_SECRET_KEY", _RECIPE_LITERAL)
    problem = secretbox.key_problem()
    assert problem and "ELENCHUS_SECRET_KEY" in problem
    assert "not its output" in problem
    assert _RECIPE_LITERAL not in problem


def test_startup_reports_an_unexpanded_master_key(monkeypatch, caplog):
    """The lifespan's check: an ERROR in the journal and a stored alert,
    and the server carries on (refusing the key would lose the LLM key)."""
    from elenchus import alerting

    seen = []
    monkeypatch.setattr(alerting, "dispatch", lambda alert: seen.append(alert) or True)

    monkeypatch.setenv("ELENCHUS_SECRET_KEY", "a-perfectly-good-master-key-0123456789")
    with caplog.at_level("ERROR", logger="elenchus.server"):
        assert server._check_master_key() is True
    assert seen == [] and not caplog.records

    monkeypatch.setenv("ELENCHUS_SECRET_KEY", _RECIPE_LITERAL)
    with caplog.at_level("ERROR", logger="elenchus.server"):
        assert server._check_master_key() is False
    assert [r.levelname for r in caplog.records] == ["ERROR"]
    assert "ELENCHUS_SECRET_KEY" in caplog.records[0].getMessage()
    assert len(seen) == 1
    assert seen[0].category == "secret_key.unexpanded"
    assert seen[0].severity is alerting.Severity.HIGH
    # it still encrypts and decrypts: the stored key is not lost by the check
    assert secretbox.decrypt(secretbox.encrypt("sk-ant-x")) == "sk-ant-x"


def test_a_failing_alert_channel_cannot_stop_startup(monkeypatch):
    from elenchus import alerting

    def boom(alert):
        raise RuntimeError("no channel")

    monkeypatch.setattr(alerting, "dispatch", boom)
    monkeypatch.setenv("ELENCHUS_SECRET_KEY", _RECIPE_LITERAL)
    assert server._check_master_key() is False


def test_secretbox_wrong_master_key_returns_none(monkeypatch):
    monkeypatch.setenv("ELENCHUS_SECRET_KEY", _MASTER)
    token = secretbox.encrypt("sk-ant-secret")
    monkeypatch.setenv("ELENCHUS_SECRET_KEY", "a-different-master-key")
    assert secretbox.decrypt(token) is None  # rotated/changed key invalidates


# ── admin gating ──


def test_get_settings_requires_authentication():
    assert client.get("/api/settings").status_code == 401


def test_settings_forbidden_for_non_admin():
    _login("user", "user@example.com")
    assert client.get("/api/settings").status_code == 403
    assert client.put("/api/settings", json={"model": "gpt-4o"}).status_code == 403


@patch("elenchus.server.opponent.reconfigure")
def test_admin_get_payload_shape_never_leaks_key(_mock_reconfig):
    _login("admin", "admin@example.com")
    r = client.get("/api/settings")
    assert r.status_code == 200
    data = r.json()
    for field in (
        "model",
        "base_url",
        "protocol",
        "has_api_key",
        "key_persisted",
        "persistence_available",
    ):
        assert field in data
    assert "api_key" not in data and "_api_key" not in data


# ── persistence + encryption ──


@patch("elenchus.server.opponent.reconfigure")
def test_put_persists_key_encrypted(_mock_reconfig, monkeypatch):
    monkeypatch.setenv("ELENCHUS_SECRET_KEY", _MASTER)
    _login("admin", "admin@example.com")
    r = client.put(
        "/api/settings",
        json={"api_key": "sk-ant-live-123", "base_url": "https://openrouter.ai/api/v1"},
    )
    assert r.status_code == 200
    assert r.json()["key_persisted"] is True

    con = get_registry().platform_con()
    stored = pdb.get_setting(con, server._S_API_KEY_ENC)
    assert stored is not None and "sk-ant-live-123" not in stored  # ciphertext, not plaintext
    assert secretbox.decrypt(stored) == "sk-ant-live-123"
    assert pdb.get_setting(con, server._S_BASE_URL) == "https://openrouter.ai/api/v1"


@patch("elenchus.server.opponent.reconfigure")
def test_put_without_master_key_does_not_persist(_mock_reconfig, monkeypatch):
    monkeypatch.delenv("ELENCHUS_SECRET_KEY", raising=False)
    _login("admin", "admin@example.com")
    r = client.put("/api/settings", json={"api_key": "sk-ant-ephemeral"})
    assert r.status_code == 200
    assert r.json()["key_persisted"] is False
    # Live opponent still reconfigured (key applied in-memory)...
    _mock_reconfig.assert_called_once()
    # ...but nothing encrypted was stored.
    assert pdb.get_setting(get_registry().platform_con(), server._S_API_KEY_ENC) is None


def test_persisted_settings_applied_on_restart(monkeypatch):
    """Simulate a restart: persist settings, then run the startup loader and
    confirm the opponent is reconfigured with the decrypted key + endpoint."""
    monkeypatch.setenv("ELENCHUS_SECRET_KEY", _MASTER)
    server._persist_llm_settings(
        model="claude-sonnet-4-6",
        base_url="https://openrouter.ai/api/v1",
        api_key="sk-ant-persisted",
    )
    with patch("elenchus.server.opponent.reconfigure") as mock_reconfig:
        server._apply_persisted_llm_settings()
        mock_reconfig.assert_called_once()
        kwargs = mock_reconfig.call_args.kwargs
        assert kwargs["model"] == "claude-sonnet-4-6"
        assert kwargs["base_url"] == "https://openrouter.ai/api/v1"
        assert kwargs["api_key"] == "sk-ant-persisted"  # decrypted on load


def test_restart_loader_skips_key_when_master_key_missing(monkeypatch):
    """A persisted (encrypted) key cannot be decrypted without the master
    key; the loader must not pass a garbage/None-derived key as if valid."""
    monkeypatch.setenv("ELENCHUS_SECRET_KEY", _MASTER)
    server._persist_llm_settings(model="claude-sonnet-4-6", api_key="sk-ant-persisted")
    monkeypatch.delenv("ELENCHUS_SECRET_KEY", raising=False)
    with patch("elenchus.server.opponent.reconfigure") as mock_reconfig:
        server._apply_persisted_llm_settings()
        # model still applies; api_key resolves to None (undecryptable)
        kwargs = mock_reconfig.call_args.kwargs
        assert kwargs["model"] == "claude-sonnet-4-6"
        assert kwargs["api_key"] is None
