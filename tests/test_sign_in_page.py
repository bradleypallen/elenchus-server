"""Signing in by email, and an invitation opened where someone is signed in.

Found on 27 December 2026 by the PI, creating an account from an emailed
invitation: the link opened the account the browser was signed in to and
said nothing; the sign-up page never said that the email address is what
one signs in with, so the password manager saved the display name and the
next sign-in failed; and the page went on trying to reopen the last
dialectic of the account used before, with an error at every sign-in.

The page's own code is run under Node (skipped where Node is not installed).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

INDEX = (
    Path(__file__).resolve().parents[1] / "src" / "elenchus" / "static" / "index.html"
).read_text(encoding="utf-8")

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node is not installed")


def _between(start: str, end: str, source: str = INDEX) -> str:
    i = source.index(start)
    return source[i : source.index(end, i)]


def _node(script: str, *args: str) -> dict:
    out = subprocess.run(
        [NODE, "-e", script, *args], capture_output=True, text=True, timeout=60, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


# ── The page's first look at its address ─────────────────────────────────

_GATE = _between("function AuthGate()", "// ── App ──")
_ON_MOUNT = _between("    const url = new URL(window.location.href);", "\n  }, []);", _GATE)

_GATE_HARNESS = textwrap.dedent(
    """
    const [HASH, SIGNED_IN, INVITE] = process.argv.slice(1);
    const seen = { calls: [], address: HASH };
    const window = {
      location: { href: 'https://example.test/' + HASH, hash: HASH, pathname: '/', reload() {} },
      history: { replaceState: (a, b, to) => { seen.address = to; } },
      addEventListener() {}, removeEventListener() {},
    };
    const LINK_KINDS = ['token', 'study', 'reset', 'consent', 'p', 'login'];
    const START_TIMEOUT_MS = 1;
    const linkTo = (k, c) => '/#' + k + '=' + c;
    const withCode = (code, opts) => ({ ...opts, code });
    const fail = (status, unreachable) => Object.assign(new Error('x'), { status, unreachable });
    const api = async (path, opts) => {
      seen.calls.push(path);
      if (path === '/api/auth/me') {
        if (SIGNED_IN !== 'yes') throw fail(401);
        return { display_name: 'Admin' };
      }
      if (path === '/api/auth/invites/~') {
        if (INVITE === 'open') return { role: 'judge', needs_email: false, email: 'j@example.org' };
        throw INVITE === 'unreachable' ? fail(undefined, true) : fail(404);
      }
      throw fail(500);
    };
    const set = (k) => (v) => { seen[k] = typeof v === 'function' ? v(seen[k]) : v; };
    const setPhase = set('phase'), setActor = set('actor'), setInitialToken = set('token');
    const setConsentToken = set('c'), setPageToken = set('pg'), setResetToken = set('r');
    const setLoginNote = set('n'), setStudyError = set('s');
    (() => {
      ON_MOUNT
    })();
    setTimeout(() => console.log(JSON.stringify(seen)), 30);
    """
)


def _open(address: str, *, signed_in: bool, invite: str = "open") -> dict:
    return _node(
        _GATE_HARNESS.replace("ON_MOUNT", _ON_MOUNT), address, "yes" if signed_in else "no", invite
    )


@needs_node
class TestAnInvitationLink:
    def test_where_someone_is_signed_in_it_asks(self):
        r = _open("#token=abc", signed_in=True)
        assert r["phase"] == "invited-signed-in"
        assert r["token"] == "abc" and r["actor"] == {"display_name": "Admin"}
        assert r["address"] == "#token=abc"  # still there if the page is reloaded

    def test_where_nobody_is_signed_in_it_opens_the_sign_up_form(self):
        r = _open("#token=abc", signed_in=False)
        assert (r["phase"], r["token"]) == ("signup", "abc")

    def test_ones_own_used_link_opens_the_account(self):
        r = _open("#token=abc", signed_in=True, invite="used")
        assert (r["phase"], r["address"]) == ("authed", "/")

    def test_no_answer_keeps_the_link_for_another_try(self):
        r = _open("#token=abc", signed_in=True, invite="unreachable")
        assert (r["phase"], r["address"]) == ("unreachable", "#token=abc")

    def test_without_a_link_nothing_is_asked(self):
        r = _open("", signed_in=True)
        assert r["phase"] == "authed"
        assert r["calls"] == ["/api/auth/me"]


def test_the_question_names_the_account_and_offers_both_ways():
    view = _between("if (phase === 'invited-signed-in')", "if (phase === 'signup')", _GATE)
    assert "actor.display_name" in view and "actor.email" in view
    assert "SIGN OUT AND CONTINUE" in view and "'/api/auth/logout'" in view
    assert "stay signed in" in view


# ── The last dialectic, remembered by the browser ────────────────────────

_RESTORE_HARNESS = textwrap.dedent(
    """
    const [STATUS, RESTORING] = process.argv.slice(1);
    const seen = { current: 'Mine', error: null };
    const isParticipant = false;
    const extractResponseText = (s) => s;
    const api = async () => {
      throw Object.assign(new Error("Dialectic 'Mine' not found"), { status: Number(STATUS) });
    };
    const setCurrent = (v) => { seen.current = v; }, setError = (v) => { seen.error = v; };
    const setCurrentSessionId = () => {}, setState = () => {}, setMessages = () => {}, setView = () => {};
    OPEN
    openDialectic('Mine', null, RESTORING === 'yes').then(() => console.log(JSON.stringify(seen)));
    """
)


def _reopen(status: int, *, restoring: bool) -> dict:
    source = _between("const openDialectic = async", "const deleteDialectic = async")
    return _node(
        _RESTORE_HARNESS.replace("OPEN", source), str(status), "yes" if restoring else "no"
    )


@needs_node
class TestTheLastDialectic:
    def test_one_this_account_cannot_see_is_forgotten_in_silence(self):
        # `current` null is what clears the browser's note of it.
        assert _reopen(404, restoring=True) == {"current": None, "error": None}

    def test_any_other_trouble_is_said_and_it_is_not_forgotten(self):
        r = _reopen(500, restoring=True)
        assert r["current"] == "Mine" and r["error"]

    def test_one_opened_from_the_list_still_says_what_went_wrong(self):
        assert _reopen(404, restoring=False)["error"]


def test_the_restore_says_that_it_is_one():
    assert "if (saved) openDialectic(saved, rememberedSession(saved), true);" in INDEX


# ── What one signs in with ───────────────────────────────────────────────


def _tags(source: str) -> list[str]:
    return re.findall(r"<input\n.*?/>", source, re.S)


class TestTheForms:
    def test_the_sign_up_form_shows_the_address_right_above_the_password(self):
        form = _between("function Signup(", "function MagicLink(")
        assert "You'll sign in with this address:" in form
        marks = [m.group(1) for t in _tags(form) if (m := re.search(r'autoComplete="([^"]+)"', t))]
        # The display name must not be the field a password manager takes for
        # the user name: the field before the password.
        assert marks == ["name", "username", "username", "new-password"]

    def test_the_sign_in_form_asks_for_an_email_address(self):
        form = _between("function Login(", "function Signup(")
        assert 'placeholder="email address"' in form
        assert 'autoComplete="username"' in form and 'autoComplete="current-password"' in form


_SIGN_IN_HARNESS = textwrap.dedent(
    """
    const [email, password] = process.argv.slice(1);
    const seen = { error: null, sent: 0, in: false };
    const API = '', busy = false;
    const window = { dispatchEvent() {} };
    class CustomEvent {}
    globalThis.fetch = async () => {
      seen.sent += 1;
      return new Response(JSON.stringify({ detail: 'Invalid email or password' }), { status: 401 });
    };
    const setBusy = () => {}, setError = (v) => { seen.error = v; }, onAuthed = () => { seen.in = true; };
    API_SOURCE
    SUBMIT
    submit().then(() => console.log(JSON.stringify(seen)));
    """
)


@needs_node
class TestARefusedSignIn:
    """The form's own code over the page's own request helper: the helper
    used to drop the status of a 401, so the form could not tell."""

    def _submit(self, email: str) -> dict:
        api = _between("const UNREACHABLE_MESSAGE", "// ── Opponent response parsing ──")
        login = _between("function Login(", "function Signup(")
        submit = _between("  const submit = async () => {", "\n  };\n", login) + "\n  };\n"
        script = _SIGN_IN_HARNESS.replace("API_SOURCE", api).replace("SUBMIT", submit)
        return _node(script, email, "a-password")

    def test_a_display_name_is_told_what_to_type(self):
        r = self._submit("bpa-uva")
        assert r["error"] == "Sign in with your email address, not your display name."
        assert (r["sent"], r["in"]) == (1, False)  # an account may have a name without an @

    def test_an_address_hears_what_the_server_says(self):
        assert self._submit("jo@example.org")["error"] == "Invalid email or password"
