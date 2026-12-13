"""Tests for the address in the links the server writes into mail
(`public_url.py`, `ELENCHUS_PUBLIC_URL`).

Behind a web server the operator does not configure, the address a
request arrives at can be `http://127.0.0.1:8080` — and an invitation
that begins with it is useless to the person who receives it. These
tests hold the four routes that send a link to the stated address when
one is set, to the request's own when none is, and never to a value
that cannot be the start of a link.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import elenchus.server as srv
from elenchus import auth, email_service, notice, public_url
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

INDEX = Path(__file__).resolve().parent.parent / "src" / "elenchus" / "static" / "index.html"
PUBLIC = "https://study.example.org"


def _con():
    return get_registry().platform_con()


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv(public_url.ENV, raising=False)
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in (
            "audit_log",
            "alerts",
            "password_resets",
            "magic_links",
            "invites",
            "auth_sessions",
            "sessions",
            "bases",
            "actors",
        ):
            con.execute(f"DELETE FROM {table}")
    for _name, handle in list(reg._handles.items()):
        with contextlib.suppress(Exception):
            handle.state.base.con.close()
    reg._handles.clear()
    yield


class _Outbox:
    def __init__(self):
        self.sent: list[tuple[str, str, str]] = []

    def send(self, to: str, subject: str, body: str) -> None:
        self.sent.append((to, subject, body))


@pytest.fixture
def outbox():
    box = _Outbox()
    email_service.set_email_service(box)
    yield box
    email_service._service = None


def _actor(kind: str, email: str | None = None) -> int:
    actor_id = pdb.create_actor(
        _con(),
        kind=kind,
        email=email or f"{kind}-{os.urandom(3).hex()}@example.com",
        display_name=kind.title(),
        password_hash=auth.hash_password("pw"),
    )
    with get_registry().platform_lock:
        pdb.record_terms_acceptance(_con(), actor_id, notice.NOTICE_VERSION)
    return actor_id


def _admin() -> TestClient:
    c = TestClient(app)
    c.cookies.set(auth.SESSION_COOKIE, auth.create_session(_actor("admin")))
    return c


def _link(body: str) -> str:
    """The one line of a mail's body that is a link."""
    links = [w for w in body.split() if "://" in w or w.startswith("/")]
    assert len(links) == 1, body
    return links[0]


# ── The setting itself ───────────────────────────────────────────────


class TestParse:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("https://study.example.org", "https://study.example.org"),
            ("https://study.example.org/", "https://study.example.org"),
            ("  https://study.example.org  ", "https://study.example.org"),
            ("HTTPS://Study.Example.ORG", "https://study.example.org"),
            ("https://example.org:8443", "https://example.org:8443"),
            ("https://example.org/elenchus/", "https://example.org/elenchus"),
            ("http://localhost:8741", "http://localhost:8741"),
            ("http://[::1]:8080", "http://[::1]:8080"),
        ],
    )
    def test_an_address_is_taken_as_the_start_of_a_link(self, raw, expected):
        assert public_url.parse(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "study.example.org",  # no scheme
            "ftp://study.example.org",
            "https://",
            "https://user:pw@study.example.org",
            "https://study.example.org/?next=1",
            "https://study.example.org/#top",
            "https://study example.org",
            "https://study.example.org:notaport",
            "https://study.example.org:99999",
            "$(hostname -f)",  # an env file is not a shell script
        ],
    )
    def test_anything_else_is_refused_with_a_sentence(self, raw):
        with pytest.raises(public_url.PublicURLError) as e:
            public_url.parse(raw)
        message = str(e.value)
        assert public_url.ENV in message and message.endswith(".")

    def test_status_reads_the_environment_each_time(self, monkeypatch):
        assert public_url.status() == {"set": False, "configured": None, "problem": None}
        monkeypatch.setenv(public_url.ENV, PUBLIC + "/")
        assert public_url.status() == {"set": True, "configured": PUBLIC, "problem": None}
        assert public_url.configured() == PUBLIC and public_url.problem() is None
        monkeypatch.setenv(public_url.ENV, "study.example.org")
        state = public_url.status()
        assert state["set"] and state["configured"] is None and public_url.ENV in state["problem"]
        monkeypatch.setenv(public_url.ENV, "  ")
        assert public_url.status()["set"] is False

    def test_the_module_stands_alone(self):
        """It is read by the startup check before anything else is up."""
        source = (Path(public_url.__file__)).read_text(encoding="utf-8")
        assert "from ." not in source and "import elenchus" not in source


# ── The four routes that mail a link ─────────────────────────────────


class TestMailedLinks:
    def _invite(self, admin: TestClient) -> None:
        r = admin.post(
            "/api/admin/invites", json={"role": "judge", "intended_email": "judge@example.org"}
        )
        assert r.status_code == 200, r.text

    def _login_link(self, _admin: TestClient) -> None:
        _actor("user", "reader@example.org")
        r = TestClient(app).post("/api/auth/magic-link", json={"email": "reader@example.org"})
        assert r.status_code == 200, r.text

    def _forgot(self, _admin: TestClient) -> None:
        _actor("user", "forgetful@example.org")
        r = TestClient(app).post(
            "/api/auth/forgot-password", json={"email": "forgetful@example.org"}
        )
        assert r.status_code == 200, r.text

    def _admin_reset(self, admin: TestClient) -> None:
        user_id = _actor("user", "locked-out@example.org")
        r = admin.post(f"/api/admin/users/{user_id}/reset-password")
        assert r.status_code == 200, r.text

    ROUTES = ("_invite", "_login_link", "_forgot", "_admin_reset")

    @pytest.mark.parametrize("route", ROUTES)
    def test_without_the_setting_a_link_begins_where_the_request_arrived(self, route, outbox):
        getattr(self, route)(_admin())
        assert len(outbox.sent) == 1
        assert _link(outbox.sent[0][2]).startswith("http://testserver/")

    @pytest.mark.parametrize("route", ROUTES)
    def test_with_the_setting_every_link_begins_with_it(self, route, outbox, monkeypatch):
        monkeypatch.setenv(public_url.ENV, PUBLIC + "/")
        getattr(self, route)(_admin())
        assert len(outbox.sent) == 1
        link = _link(outbox.sent[0][2])
        assert link.startswith(PUBLIC + "/") and "testserver" not in link
        assert not link.startswith(PUBLIC + "//")

    @pytest.mark.parametrize("route", ROUTES)
    def test_an_unusable_setting_is_never_put_in_a_link(self, route, outbox, monkeypatch):
        monkeypatch.setenv(public_url.ENV, "study.example.org")  # no scheme
        getattr(self, route)(_admin())
        assert len(outbox.sent) == 1
        assert _link(outbox.sent[0][2]).startswith("http://testserver/")

    def test_no_route_reads_the_request_address_directly(self):
        """A new route that mails a link must go through `public_url.base_url`."""
        source = Path(srv.__file__).read_text(encoding="utf-8")
        assert "request.base_url" not in source
        assert source.count("public_url.base_url(request)") >= 5


# ── Startup, and what the System tab is told ─────────────────────────


class TestStartupCheck:
    def test_unset_or_usable_is_logged_and_passes(self, monkeypatch, caplog):
        from elenchus import alerting

        seen = []
        monkeypatch.setattr(alerting, "dispatch", lambda alert: seen.append(alert) or True)
        with caplog.at_level("INFO", logger="elenchus.server"):
            assert srv._check_public_url() is True
        assert "address each request arrives at" in caplog.records[-1].getMessage()
        monkeypatch.setenv(public_url.ENV, PUBLIC)
        with caplog.at_level("INFO", logger="elenchus.server"):
            assert srv._check_public_url() is True
        assert PUBLIC in caplog.records[-1].getMessage()
        assert seen == [] and all(r.levelname == "INFO" for r in caplog.records)

    def test_an_unusable_setting_is_an_error_and_an_alert(self, monkeypatch, caplog):
        from elenchus import alerting

        seen = []
        monkeypatch.setattr(alerting, "dispatch", lambda alert: seen.append(alert) or True)
        monkeypatch.setenv(public_url.ENV, "$(hostname -f)")
        with caplog.at_level("ERROR", logger="elenchus.server"):
            assert srv._check_public_url() is False
        assert [r.levelname for r in caplog.records] == ["ERROR"]
        assert public_url.ENV in caplog.records[0].getMessage()
        assert len(seen) == 1
        assert seen[0].category == "public_url.invalid"
        assert seen[0].severity is alerting.Severity.HIGH

    def test_a_failing_alert_channel_cannot_stop_startup(self, monkeypatch):
        from elenchus import alerting

        def boom(alert):
            raise RuntimeError("no channel")

        monkeypatch.setattr(alerting, "dispatch", boom)
        monkeypatch.setenv(public_url.ENV, "nonsense")
        assert srv._check_public_url() is False


class TestSystemTab:
    def test_the_page_is_told_where_a_mailed_link_would_begin(self, monkeypatch):
        monkeypatch.setattr(srv, "_LISTENING", None)
        admin = _admin()
        net = admin.get("/api/admin/system").json()["network"]
        assert net == {
            "listen": None,
            "public_url": None,
            "public_url_problem": None,
            "mail_links_base": "http://testserver",
        }
        monkeypatch.setenv(public_url.ENV, PUBLIC)
        net = admin.get("/api/admin/system").json()["network"]
        assert net["public_url"] == PUBLIC and net["mail_links_base"] == PUBLIC
        monkeypatch.setenv(public_url.ENV, "study.example.org")
        net = admin.get("/api/admin/system").json()["network"]
        assert net["public_url"] is None and net["mail_links_base"] == "http://testserver"
        assert public_url.ENV in net["public_url_problem"]

    def test_the_page_is_told_the_sampling_and_the_libraries(self):
        body = _admin().get("/api/admin/system").json()
        assert set(body["sampling"]) == {"temperature_sent", "temperature_configured", "problem"}
        assert body["sampling"]["temperature_sent"] == srv.opponent.temperature
        assert set(body["libraries"]) == {"anthropic", "openai"}

    def test_the_page_is_told_which_duckdb(self, caplog, monkeypatch):
        import duckdb

        from elenchus import alerting

        monkeypatch.setattr(alerting, "dispatch", lambda alert: True)
        body = _admin().get("/api/admin/system").json()
        assert body["duckdb"] == {"version": duckdb.__version__, "problem": srv._duckdb_problem()}
        with caplog.at_level("INFO", logger="elenchus.server"):
            assert srv._check_duckdb() is (srv._duckdb_problem() is None)
        assert caplog.records[0].getMessage() == f"DuckDB {duckdb.__version__}"
        html = INDEX.read_text(encoding="utf-8")
        start = html.index("function AdminSystemTab(")
        tab = html[start : html.index("\nfunction ", start + 10)]
        assert "sys.duckdb.version" in tab and "sys.duckdb.problem" in tab

    def test_the_page_is_told_how_long_a_model_call_may_take(self, caplog, monkeypatch):
        from elenchus import alerting, llm_client

        body = _admin().get("/api/admin/system").json()
        assert body["llm_limits"] == {
            "request_seconds": srv.opponent._llm_client.request_timeout_s,
            "call_seconds": srv.opponent._llm_client.max_call_s,
            "summary_seconds": 20.0,
            "problems": [],
        }
        with caplog.at_level("INFO", logger="elenchus.server"):
            assert srv._check_llm_limits() is True
        assert "one request at most 60 s" in caplog.records[0].getMessage()
        assert "a whole call (retries and waits included) at most 90 s" in caplog.text

        # A setting that is not a number: not used, said at startup, shown on the page.
        seen = []
        monkeypatch.setattr(alerting, "dispatch", lambda alert: seen.append(alert) or True)
        monkeypatch.setenv(llm_client.CALL_SECONDS_ENV, "two minutes")
        caplog.clear()
        with caplog.at_level("ERROR", logger="elenchus.server"):
            assert srv._check_llm_limits() is False
        assert [r.levelname for r in caplog.records] == ["ERROR"]
        assert "two minutes" in caplog.text and "stays 90 seconds" in caplog.text
        assert [a.category for a in seen] == ["llm_limits.invalid"]
        shown = _admin().get("/api/admin/system").json()["llm_limits"]
        assert shown["call_seconds"] == 90.0 and len(shown["problems"]) == 1

        def boom(alert):
            raise RuntimeError("no channel")

        monkeypatch.setattr(alerting, "dispatch", boom)
        assert srv._check_llm_limits() is False  # and it never raises

        html = INDEX.read_text(encoding="utf-8")
        start = html.index("function AdminSystemTab(")
        tab = html[start : html.index("\nfunction ", start + 10)]
        assert "sys.llm_limits.request_seconds" in tab and "sys.llm_limits.call_seconds" in tab
        assert "sys.llm_limits.problems" in tab

    def test_the_page_shows_the_sampling_and_the_library(self):
        html = INDEX.read_text(encoding="utf-8")
        start = html.index("function AdminSystemTab(")
        tab = html[start : html.index("\nfunction ", start + 10)]
        assert "sys.sampling.temperature_sent" in tab and "sys.sampling.problem" in tab
        assert "sys.libraries.anthropic" in tab

    def test_the_page_is_told_where_the_server_listens(self, monkeypatch):
        monkeypatch.setattr(
            srv, "_LISTENING", {"host": "127.0.0.1", "port": 8080, "every_interface": False}
        )
        net = _admin().get("/api/admin/system").json()["network"]
        assert net["listen"] == {"host": "127.0.0.1", "port": 8080, "every_interface": False}

    def test_the_page_compares_it_with_the_address_in_the_browser(self):
        """The address the admin is reading the page at is the one that
        works, so the System tab measures the server's against it."""
        html = INDEX.read_text(encoding="utf-8")
        start = html.index("function AdminSystemTab(")
        tab = html[start : html.index("\nfunction ", start + 10)]
        assert "sys.network" in tab and "mail_links_base" in tab
        assert "window.location.origin" in tab
        assert "public_url_problem" in tab and "every_interface" in tab
