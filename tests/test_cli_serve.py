"""`elenchus serve` startup: the two things that decide where it runs
and what it calls — the data directory and the model — must mean what
the operator said.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import patch

import elenchus.server as srv
from elenchus.db import get_registry, init_registry
from elenchus.opponent import DEFAULT_MODEL, Opponent


class TestDataDir:
    def test_data_dir_repoints_the_registry(self, tmp_path):
        """The registry is built at import on the env directory; the flag
        must move it, not just the log line."""
        wanted = str(tmp_path / "elsewhere")
        original_dir, original_reg = srv.DATA_DIR, get_registry()
        args = SimpleNamespace(
            data_dir=wanted, model=None, api_key=None, base_url=None, protocol=None, port=18799
        )
        try:
            with (
                patch("uvicorn.run") as run,
                patch.object(srv.opponent, "reconfigure"),
            ):
                srv._run_serve(args)
            assert run.called
            assert wanted == srv.DATA_DIR and os.path.isdir(wanted)
            assert get_registry() is not original_reg
            assert get_registry().platform_path == os.path.join(wanted, "platform.duckdb")
        finally:
            srv.DATA_DIR = original_dir
            init_registry(original_dir)

    def test_without_the_flag_nothing_moves(self):
        original_dir, original_reg = srv.DATA_DIR, get_registry()
        args = SimpleNamespace(
            data_dir=None, model=None, api_key=None, base_url=None, protocol=None, port=18799
        )
        with patch("uvicorn.run"), patch.object(srv.opponent, "reconfigure"):
            srv._run_serve(args)
        assert original_dir == srv.DATA_DIR and get_registry() is original_reg


class TestModel:
    def test_empty_env_means_the_default(self, monkeypatch):
        monkeypatch.setenv("ELENCHUS_MODEL", "")
        assert srv._env_model() == DEFAULT_MODEL
        monkeypatch.setenv("ELENCHUS_MODEL", "   ")
        assert srv._env_model() == "   "  # not our problem to trim; it is not empty
        monkeypatch.delenv("ELENCHUS_MODEL")
        assert srv._env_model() == DEFAULT_MODEL
        monkeypatch.setenv("ELENCHUS_MODEL", "claude-opus-4-8")
        assert srv._env_model() == "claude-opus-4-8"

    def test_the_opponent_never_holds_an_empty_model(self):
        assert Opponent(api_key=None, model="").model == DEFAULT_MODEL
        assert Opponent(api_key=None, model=None).model == DEFAULT_MODEL
        assert Opponent(api_key=None).model == DEFAULT_MODEL
        assert Opponent(api_key=None, model="claude-opus-4-8").model == "claude-opus-4-8"


class TestListenAddress:
    """Where `elenchus serve` listens (`--host`, `ELENCHUS_HOST`). Behind a
    reverse proxy the plain-HTTP port must not be a second way in."""

    def _serve(self, **overrides):
        args = SimpleNamespace(
            data_dir=None, model=None, api_key=None, base_url=None, protocol=None, port=18799
        )
        for key, value in overrides.items():
            setattr(args, key, value)
        with patch("uvicorn.run") as run, patch.object(srv.opponent, "reconfigure"):
            srv._run_serve(args)
        return run

    def test_the_default_is_what_it_has_always_been(self, monkeypatch):
        monkeypatch.delenv(srv.LISTEN_HOST_ENV, raising=False)
        monkeypatch.setattr(srv, "_LISTENING", None)
        run = self._serve()
        assert run.call_args.kwargs == {"host": "0.0.0.0", "port": 18799}
        assert srv._LISTENING == {"host": "0.0.0.0", "port": 18799, "every_interface": True}

    def test_the_environment_narrows_it(self, monkeypatch, caplog):
        monkeypatch.setenv(srv.LISTEN_HOST_ENV, " 127.0.0.1 ")
        monkeypatch.setattr(srv, "_LISTENING", None)
        with caplog.at_level("INFO", logger="elenchus.server"):
            run = self._serve()
        assert run.call_args.kwargs["host"] == "127.0.0.1"
        assert srv._LISTENING == {"host": "127.0.0.1", "port": 18799, "every_interface": False}
        assert any("Listening on 127.0.0.1 only" in r.getMessage() for r in caplog.records)

    def test_the_flag_wins_over_the_environment(self, monkeypatch):
        monkeypatch.setenv(srv.LISTEN_HOST_ENV, "127.0.0.1")
        monkeypatch.setattr(srv, "_LISTENING", None)
        run = self._serve(host="::1")
        assert run.call_args.kwargs["host"] == "::1"

    def test_an_empty_value_means_the_default(self, monkeypatch):
        monkeypatch.setenv(srv.LISTEN_HOST_ENV, "   ")
        assert srv._listen_host() == "0.0.0.0"
        assert srv._listen_host("") == "0.0.0.0"
        monkeypatch.delenv(srv.LISTEN_HOST_ENV)
        assert srv._listen_host() == "0.0.0.0"

    def test_listening_everywhere_says_how_to_narrow_it(self, monkeypatch, caplog):
        monkeypatch.delenv(srv.LISTEN_HOST_ENV, raising=False)
        monkeypatch.setattr(srv, "_LISTENING", None)
        with caplog.at_level("INFO", logger="elenchus.server"):
            self._serve()
        lines = [r.getMessage() for r in caplog.records]
        assert any("every network interface" in m and srv.LISTEN_HOST_ENV in m for m in lines)

    def test_serve_takes_a_host_flag(self):
        import argparse

        parser = argparse.ArgumentParser()
        srv._add_serve_args(parser)
        assert parser.parse_args(["--host", "127.0.0.1"]).host == "127.0.0.1"
        assert parser.parse_args([]).host is None
