"""Credentials stay out of the request log (`log_redaction.py`).

The web server writes the address of every request to the application's
log, and the log is kept for the whole study. Until this module, a
participant's page link (`/?p=<token>`, which never changes), consent and
session links, invitations and sign-in links were written there in full.
"""

from __future__ import annotations

import inspect
import logging
import re
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from elenchus import log_redaction
from elenchus.log_redaction import MARK, QUERY_KEYS, RedactCredentials, redact_path

TOKEN = "Zq3xV8kP0rT5yW2nB7mC4dF9hJ1sL6aE-uG_oI3tR8w"  # the shape of secrets.token_urlsafe(32)
INDEX_HTML = Path(__file__).resolve().parents[1] / "src" / "elenchus" / "static" / "index.html"

#: Query parameters the page reads that are not credentials. A new one goes
#: here; a new credential goes into `log_redaction.QUERY_KEYS`.
NOT_CREDENTIALS: frozenset[str] = frozenset()


class TestRedactPath:
    @pytest.mark.parametrize("key", sorted(QUERY_KEYS))
    def test_every_credential_query_parameter(self, key):
        assert redact_path(f"/?{key}={TOKEN}") == f"/?{key}={MARK}"

    @pytest.mark.parametrize(
        "path, expected",
        [
            (f"/api/participant/{TOKEN}", f"/api/participant/{MARK}"),
            (f"/api/participant/{TOKEN}/material", f"/api/participant/{MARK}/material"),
            (f"/api/participant/{TOKEN}/consent", f"/api/participant/{MARK}/consent"),
            (f"/api/consent/{TOKEN}", f"/api/consent/{MARK}"),
            (f"/api/study/{TOKEN}", f"/api/study/{MARK}"),
            (f"/api/auth/invites/{TOKEN}", f"/api/auth/invites/{MARK}"),
            (f"/api/auth/magic/{TOKEN}", f"/api/auth/magic/{MARK}"),
            (f"/api/admin/invites/{TOKEN}", f"/api/admin/invites/{MARK}"),
            (f"/api/admin/study/tokens/{TOKEN}", f"/api/admin/study/tokens/{MARK}"),
        ],
    )
    def test_every_credential_path(self, path, expected):
        assert redact_path(path) == expected

    @pytest.mark.parametrize(
        "path",
        [
            "/healthz",
            "/api/study/session",
            "/api/study/session/positum",
            "/api/study/instruments",
            "/api/study/session/12/survey",
            "/api/sessions/3/message",
            "/api/admin/access-log?limit=200",
            "/api/admin/study/tokens",
            "/api/admin/invites",
            "/?page=2",
            "/?p=",
            "/static/index.html",
        ],
    )
    def test_addresses_without_a_credential_are_unchanged(self, path):
        assert redact_path(path) == path

    def test_other_query_parameters_are_kept(self):
        assert redact_path(f"/?x=1&p={TOKEN}&y=2") == f"/?x=1&p={MARK}&y=2"

    def test_a_path_and_a_query_together(self):
        assert (
            redact_path(f"/api/study/{TOKEN}?token={TOKEN}") == f"/api/study/{MARK}?token={MARK}"
        )


class TestTheApplicationIsCovered:
    def test_every_route_that_takes_a_token(self):
        from elenchus.server import app

        paths = sorted({r.path for r in app.routes if "{token}" in getattr(r, "path", "")})
        assert len(paths) >= 7, paths
        for path in paths:
            sample = re.sub(r"\{[^}]+\}", "1", path.replace("{token}", TOKEN))
            redacted = redact_path(sample)
            assert TOKEN not in redacted, f"{path} would write its token to the log"
            assert MARK in redacted

    def test_every_query_parameter_the_page_reads(self):
        read = set(re.findall(r"searchParams\.get\('([^']+)'\)", INDEX_HTML.read_text()))
        assert read, "the page reads no query parameters? the pattern no longer matches index.html"
        unknown = read - QUERY_KEYS - NOT_CREDENTIALS
        assert not unknown, (
            f"the page reads {sorted(unknown)} from its address: add each to "
            "log_redaction.QUERY_KEYS if it is a credential, or to NOT_CREDENTIALS here"
        )
        assert read >= QUERY_KEYS, (
            f"QUERY_KEYS names keys the page no longer reads: {sorted(QUERY_KEYS - read)}"
        )

    def test_the_server_installs_it_first_thing(self):
        from elenchus import server

        source = inspect.getsource(server.lifespan)
        assert "log_redaction.install()" in source
        assert source.index("log_redaction.install()") < source.index("migrate_platform")


def _access_record(path: str) -> logging.LogRecord:
    """A record shaped exactly as uvicorn writes a request line."""
    return logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:0", "GET", path, "1.1", 200),
        None,
    )


class TestTheFilter:
    def test_masks_the_request_line(self):
        record = _access_record(f"/?p={TOKEN}")
        assert RedactCredentials().filter(record) is True
        assert record.getMessage() == f'127.0.0.1:0 - "GET /?p={MARK} HTTP/1.1" 200'

    def test_with_uvicorns_own_formatter(self):
        from uvicorn.logging import AccessFormatter

        record = _access_record(f"/api/participant/{TOKEN}/material")
        RedactCredentials().filter(record)
        line = AccessFormatter(
            '%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False
        ).format(record)
        assert TOKEN not in line
        assert f"/api/participant/{MARK}/material" in line

    @pytest.mark.parametrize("args", [None, {}, ("only one",), (1, 2, 3)])
    def test_never_drops_or_raises(self, args):
        record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 0, "x %s", args, None)
        assert RedactCredentials().filter(record) is True

    def test_installed_once(self):
        logger = logging.getLogger("test.log_redaction.once")
        log_redaction.install(logger.name)
        log_redaction.install(logger.name)
        assert sum(isinstance(f, RedactCredentials) for f in logger.filters) == 1


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class TestARealServer:
    """The record shape is uvicorn's, not ours: run the installed uvicorn,
    request credential-bearing addresses, and read what it logged."""

    def test_the_request_log_carries_no_token(self):
        import uvicorn

        async def tiny_app(scope, receive, send):
            if scope["type"] != "http":
                return
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [(b"content-type", b"text/plain")],
                }
            )
            await send({"type": "http.response.body", "body": b"ok"})

        access = logging.getLogger("uvicorn.access")
        handler = _Collect()
        old_level, old_filters = access.level, list(access.filters)
        access.addHandler(handler)
        access.setLevel(logging.INFO)
        log_redaction.install()
        server = uvicorn.Server(
            uvicorn.Config(tiny_app, host="127.0.0.1", port=0, log_config=None, lifespan="off")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.05)
            assert server.started, "uvicorn did not start"
            port = server.servers[0].sockets[0].getsockname()[1]
            for path in (f"/?p={TOKEN}", f"/api/study/{TOKEN}", "/api/study/session"):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as r:
                    assert r.status == 200
            deadline = time.monotonic() + 5
            while len(handler.lines) < 3 and time.monotonic() < deadline:
                time.sleep(0.05)
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            access.removeHandler(handler)
            access.setLevel(old_level)
            access.filters[:] = old_filters
        assert len(handler.lines) == 3, handler.lines
        assert not any(TOKEN in line for line in handler.lines), handler.lines
        assert f"GET /?p={MARK} HTTP/1.1" in handler.lines[0]
        assert f"GET /api/study/{MARK} HTTP/1.1" in handler.lines[1]
        assert "GET /api/study/session HTTP/1.1" in handler.lines[2]
