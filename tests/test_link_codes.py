"""The codes in links never reach an address a server is asked for
(link_codes.py): they stand behind a `#` in the link and go in a header
when the page uses them."""

from __future__ import annotations

import logging
import re
import socket
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from elenchus import auth, email_service, link_codes, server
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.link_codes import HEADER, PLACEHOLDER, link, with_code
from elenchus.log_redaction import PATH_PREFIXES

INDEX = (Path(server.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
CODE = "Ab3_-" * 8 + "xyz"  # the shape of secrets.token_urlsafe(32)


def _scope(path: str, code: str | None = CODE) -> dict:
    headers = [] if code is None else [(HEADER.lower().encode(), code.encode("latin-1"))]
    return {"type": "http", "path": path, "raw_path": path.encode(), "headers": headers}


class TestPuttingTheCodeBack:
    @pytest.mark.parametrize("prefix", PATH_PREFIXES)
    @pytest.mark.parametrize("tail", ["", "/material"])
    def test_under_every_prefix_that_takes_one(self, prefix, tail):
        scope = _scope(f"{prefix}{PLACEHOLDER}{tail}")
        out = with_code(scope)
        assert out["path"] == f"{prefix}{CODE}{tail}"
        assert out["raw_path"] == out["path"].encode()
        assert scope["path"] == f"{prefix}{PLACEHOLDER}{tail}", "what the web server logs"

    @pytest.mark.parametrize(
        "path",
        [f"/api/participant/{CODE}", "/api/study/session", "/api/sessions/~", "/", "/api/study/"],
    )
    def test_nothing_else_changes(self, path):
        scope = _scope(path)
        assert with_code(scope) is scope

    @pytest.mark.parametrize("code", [None, "", "short", f"{CODE}/consent", f"../{CODE}", "x" * 8])
    def test_a_header_cannot_name_another_route(self, code):
        scope = _scope(f"/api/participant/{PLACEHOLDER}", code)
        assert with_code(scope) is scope


class TestTheApplication:
    def test_every_route_that_takes_a_code_takes_it_from_the_header(self):
        """Asked both ways with a made-up code, each route gives the same
        answer — and it is the route's own, not a missing page's."""
        client = TestClient(server.app)
        seen = 0
        for route in server.app.routes:
            path = getattr(route, "path", "")
            if "{token}" not in path:
                continue
            for method in route.methods - {"HEAD", "OPTIONS"}:
                before = client.request(method, path.replace("{token}", CODE), json={})
                now = client.request(
                    method, path.replace("{token}", PLACEHOLDER), json={}, headers={HEADER: CODE}
                )
                assert (now.status_code, now.text) == (before.status_code, before.text), path
                assert now.status_code != 405
                seen += 1
        assert seen >= 9

    def test_without_the_header_the_placeholder_is_no_code(self):
        r = TestClient(server.app).get(f"/api/participant/{PLACEHOLDER}")
        assert r.status_code == 404


class TestTheLinks:
    def test_the_code_stands_behind_the_hash(self):
        assert link("https://example.org/", "p", CODE) == f"https://example.org/#p={CODE}"
        assert link("", "token", CODE) == f"/#token={CODE}"
        with pytest.raises(ValueError):
            link("", "q", CODE)

    def test_the_page_reads_every_kind_that_is_handed_out(self):
        kinds = re.search(r"const LINK_KINDS = \[([^\]]+)\]", INDEX).group(1)
        assert tuple(re.findall(r"'(\w+)'", kinds)) == link_codes.KINDS
        for kind in link_codes.KINDS:
            assert f"inHash.get('{kind}')" in INDEX, kind

    def test_the_page_uses_the_same_header(self):
        assert f"'{HEADER}': code" in INDEX

    def test_the_page_puts_no_code_in_an_address(self):
        assert not re.findall(r"/\?(?:p|study|consent|token|reset|login)=\$", INDEX)
        for prefix in PATH_PREFIXES:
            assert f"`{prefix}${{" not in INDEX, prefix
        for call in re.findall(r"^.*/~.*$", INDEX, re.M):
            assert "withCode(" in call or "const url =" in call or call.strip().startswith("//"), (
                call
            )

    def test_an_older_link_is_still_read(self):
        for kind in ("p", "study", "consent", "token", "reset"):
            assert f"url.searchParams.get('{kind}')" in INDEX


class TestWhatIsMailed:
    @pytest.fixture()
    def mails(self, monkeypatch):
        out: list[str] = []

        class Box:
            def send(self, to, subject, body):
                out.append(body)

        monkeypatch.setattr(email_service, "_service", Box())
        return out

    def test_every_mailed_link_opens_the_page_and_shows_the_server_no_code(self, mails):
        base = "https://example.org"
        email_service.send_invite_email(CODE, "a@example.org", "user", base)
        email_service.send_password_reset_email(CODE, "a@example.org", base)
        email_service.send_magic_link_email(CODE, "a@example.org", base)
        client = TestClient(server.app)
        for body, kind in zip(mails, ("token", "reset", "login"), strict=True):
            url = urlsplit(re.search(r"https://\S+", body).group(0))
            assert url.fragment == f"{kind}={CODE}"
            assert CODE not in url.path and not url.query
            # What a browser asks for when the link is clicked. Until
            # December 2026 the login link led to a page that did not exist.
            r = client.get(url.path or "/")
            assert r.status_code == 200 and "<title>Elenchus" in r.text

    def test_a_mailed_login_link_signs_in_once(self, mails):
        reg = get_registry()
        reg.migrate_platform()
        pdb.create_actor(
            reg.platform_con(),
            kind="user",
            email="mailed@example.org",
            display_name="M",
            password_hash=auth.hash_password("a-made-up-password"),
        )
        client = TestClient(server.app)
        assert (
            client.post("/api/auth/magic-link", json={"email": "mailed@example.org"}).status_code
            == 200
        )
        code = re.search(r"#login=(\S+)", mails[0]).group(1)
        use = lambda c: c.get(f"/api/auth/magic/{PLACEHOLDER}", headers={HEADER: code})  # noqa: E731
        assert use(client).status_code == 200
        assert client.get("/api/auth/me").json()["email"] == "mailed@example.org"
        assert use(TestClient(server.app)).status_code == 400


class TestARealServer:
    def test_the_web_servers_own_log_has_no_code_to_mask(self):
        """The request line as uvicorn writes it, without the filter that
        masks codes: what a web server in front would write too."""
        import uvicorn

        lines: list[str] = []

        class Keep(logging.Handler):
            def emit(self, record):
                lines.append(record.getMessage())

        logger = logging.getLogger("uvicorn.access")
        level, filters = logger.level, list(logger.filters)
        keep = Keep()
        logger.filters.clear()
        logger.addHandler(keep)
        logger.setLevel(logging.INFO)
        srv = uvicorn.Server(
            uvicorn.Config(server.app, port=0, log_config=None, lifespan="off", host="127.0.0.1")
        )
        thread = threading.Thread(target=srv.run, daemon=True)
        thread.start()
        try:
            while not srv.started:
                time.sleep(0.02)
            port = srv.servers[0].sockets[0].getsockname()[1]
            for path in ("/api/participant/~", "/api/participant/~/material", "/api/study/~"):
                method = "POST" if "study" in path else "GET"
                with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                    s.sendall(
                        f"{method} {path} HTTP/1.1\r\nHost: x\r\n{HEADER}: {CODE}\r\n"
                        "Content-Length: 0\r\nConnection: close\r\n\r\n".encode()
                    )
                    while s.recv(4096):
                        pass
        finally:
            srv.should_exit = True
            thread.join(timeout=5)
            logger.removeHandler(keep)
            logger.setLevel(level)
            logger.filters[:] = filters
        assert len(lines) == 3, lines
        assert all(CODE not in line and "/~" in line for line in lines), lines
