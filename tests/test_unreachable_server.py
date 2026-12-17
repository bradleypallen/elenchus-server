"""When the server cannot be reached, the page says so — within seconds,
and never as "this link isn't valid" or as a sign-in page that cannot work.

Found on 17 December 2026: a phone that had opened the site before, and
could not reach it, waited minutes on its saved copy of the page, sat on
"…", and then showed the ordinary sign-in page. A participant's own page
said its link was not valid whenever it could not load.

The service worker and the page's request helper are run under Node with a
server that never answers, one that refuses, and one that answers; the
tests are skipped where Node is not installed.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "src" / "elenchus" / "static"
SW = (STATIC / "sw.js").read_text(encoding="utf-8")
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node is not installed")


def _node(script: str) -> dict:
    out = subprocess.run(
        [NODE, "-e", script], capture_output=True, text=True, timeout=60, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


# ── The service worker ───────────────────────────────────────────────────

_SW_HARNESS = textwrap.dedent(
    """
    const vm = require('vm');
    const listeners = {};
    const cached = new Map();
    const fakeCaches = {
      open: async () => ({ addAll: async () => {}, put: async (k, v) => cached.set(k, v) }),
      match: async () => new Response('SAVED COPY', { status: 200 }),
      keys: async () => [],
    };
    const MODE = process.argv[1];
    const fakeFetch = () => {
      if (MODE === 'never') return new Promise(() => {});
      if (MODE === 'refused') return Promise.reject(new TypeError('Failed to fetch'));
      return Promise.resolve(new Response('FRESH PAGE', { status: 200 }));
    };
    const context = {
      self: { addEventListener: (k, f) => { listeners[k] = f; }, skipWaiting() {},
              clients: { claim() {} }, location: { origin: 'https://example.test' } },
      caches: fakeCaches, fetch: fakeFetch, Response, URL, Promise,
      // The navigation timeout fires after 50 ms, whatever its length.
      setTimeout: (f, ms) => setTimeout(f, Math.min(ms, 50)),
    };
    vm.createContext(context);
    vm.runInContext(SW_SOURCE, context);
    let responded;
    listeners.fetch({
      request: { url: 'https://example.test/', mode: 'navigate', method: 'GET' },
      respondWith: (p) => { responded = p; },
    });
    Promise.resolve(responded).then(async (r) => {
      console.log(JSON.stringify({ status: r.status, body: await r.text(),
                                   cacheName: vm.runInContext('CACHE_NAME', context) }));
    });
    """
)


def _navigate(mode: str) -> dict:
    script = f"const SW_SOURCE = {json.dumps(SW)};\n" + _SW_HARNESS
    out = subprocess.run(
        [NODE, "-e", script, mode], capture_output=True, text=True, timeout=60, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


@needs_node
class TestTheServiceWorker:
    def test_a_server_that_never_answers_gets_the_message_not_a_saved_copy(self):
        r = _navigate("never")
        assert r["status"] == 503
        assert "could not be reached" in r["body"]
        assert "SAVED COPY" not in r["body"]

    def test_a_refused_connection_gets_the_message(self):
        r = _navigate("refused")
        assert r["status"] == 503
        assert "could not be reached" in r["body"]
        assert "TRY AGAIN" in r["body"]

    def test_a_server_that_answers_gets_through(self):
        r = _navigate("answers")
        assert (r["status"], r["body"]) == (200, "FRESH PAGE")

    def test_the_cache_name_moved_on_so_browsers_take_the_new_worker(self):
        # v3 fell back on a saved copy; a browser keeps the old worker's
        # caches until the name changes.
        assert _navigate("answers")["cacheName"] not in (
            "elenchus-v1",
            "elenchus-v2",
            "elenchus-v3",
        )


def test_the_message_is_for_a_participant_not_an_operator():
    """The old page told whoever saw it to start the server themselves."""
    assert "Start the server" not in SW
    assert "<code>elenchus</code>" not in SW


# ── The page ─────────────────────────────────────────────────────────────


def _api_source() -> str:
    start = INDEX.index("const UNREACHABLE_MESSAGE")
    end = INDEX.index("  return res.json();\n}", start) + len("  return res.json();\n}")
    return INDEX[start:end]


_API_HARNESS = textwrap.dedent(
    """
    const API = '';
    const window = { dispatchEvent() {} };
    class CustomEvent { constructor(n) { this.n = n; } }
    let MODE = process.argv[1];
    globalThis.fetch = (url, opts) => {
      if (MODE === 'never') return new Promise((_, reject) => {
        if (opts.signal) opts.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
      });
      if (MODE === 'refused') return Promise.reject(new TypeError('Load failed'));
      if (MODE === 'notfound') return Promise.resolve(new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 }));
      if (MODE === 'error') return Promise.resolve(new Response(JSON.stringify({ detail: 'boom' }), { status: 500 }));
      return Promise.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 }));
    };
    API_SOURCE
    (async () => {
      const t0 = Date.now();
      let out;
      try {
        const body = await api('/api/x', { timeoutMs: 50 });
        out = { ok: body };
      } catch (e) {
        out = { message: e.message, unreachable: !!e.unreachable, status: e.status || null,
                view: failedToLoad(e) };
      }
      out.ms = Date.now() - t0;
      console.log(JSON.stringify(out));
    })();
    """
)


def _call(mode: str) -> dict:
    script = _API_HARNESS.replace("API_SOURCE", _api_source())
    out = subprocess.run(
        [NODE, "-e", script, mode], capture_output=True, text=True, timeout=60, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


@needs_node
class TestThePagesRequests:
    def test_no_answer_gives_up_and_says_so(self):
        r = _call("never")
        assert r["unreachable"] and r["message"].startswith("Elenchus could not be reached")
        assert r["ms"] < 5000
        assert r["view"] == {"state": "unloaded"}

    def test_a_refused_connection_says_so_in_words(self):
        r = _call("refused")
        assert r["unreachable"] and "Load failed" not in r["message"]
        assert r["view"] == {"state": "unloaded"}

    def test_only_a_404_means_the_link_is_not_valid(self):
        assert _call("notfound")["view"] == {"state": "unknown"}
        r = _call("error")
        assert not r["unreachable"] and r["status"] == 500
        assert r["view"] == {"state": "unloaded"}

    def test_an_answer_is_returned_as_before(self):
        assert _call("answers")["ok"] == {"ok": True}


def test_the_first_requests_of_a_page_have_a_time_limit():
    gate = INDEX[INDEX.index("function AuthGate()") : INDEX.index("// ── App ──")]
    assert "api('/api/auth/me', { timeoutMs: START_TIMEOUT_MS })" in gate
    assert "timeoutMs: START_TIMEOUT_MS" in gate.split("'/api/study/~'")[1].split("\n")[0]
    assert "phase === 'unreachable'" in gate
    for page in ("function ConsentPage", "function ParticipantPage"):
        body = INDEX[INDEX.index(page) : INDEX.index("\n}\n", INDEX.index(page))]
        assert "timeoutMs: START_TIMEOUT_MS" in body
        assert "failedToLoad(e)" in body
        assert "view.state === 'unloaded'" in body


def test_no_page_calls_a_failed_load_an_invalid_link():
    assert not re.search(r"catch\(\(\)\s*=>\s*setView\(\{\s*state:\s*'unknown'", INDEX)


def test_a_refresh_that_fails_keeps_the_participants_page_on_screen():
    body = INDEX[INDEX.index("function ParticipantPage") :]
    load = body[body.index("const load =") : body.index("useEffect(", body.index("const load ="))]
    assert "prev && !prev.state" in load
