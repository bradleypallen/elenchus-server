"""A topic is called what a person calls it.

A name may be a question with a "/" in it, be written in any alphabet, or
run long. Three things used to go wrong: a topic with a "/" was not
reopened when the page was reloaded, one named outside the Latin alphabet
could not be downloaded, and a very long name failed half made.
"""

import contextlib
import io
import json
import re
import tarfile
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from elenchus import auth
from elenchus import server as srv
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app
from tests.test_sign_in_page import INDEX, _between, _node, needs_node


@pytest.fixture
def u(monkeypatch):
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in ("auth_sessions", "sessions", "bases", "actors"):
            con.execute(f"DELETE FROM {table}")
    for handle in list(reg._handles.values()):
        with contextlib.suppress(Exception):
            handle.state.base.con.close()
    reg._handles.clear()
    monkeypatch.setattr(srv.opponent, "generate_summary", lambda *a, **k: "Summary.")
    uid = pdb.create_actor(
        con, kind="user", email="n@example.com", display_name="N", password_hash="h"
    )
    client = TestClient(app)
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(uid))
    yield client
    for row in client.get("/api/sessions").json():
        client.delete(f"/api/sessions/{row['session_id']}")


def _name_of(response) -> str:
    header = response.headers["content-disposition"]
    assert header.isascii()
    encoded = re.search(r"filename\*=UTF-8''(\S+)$", header)
    return unquote(encoded[1]) if encoded else re.search(r'filename="([^"]+)"', header)[1]


@pytest.mark.parametrize(
    "name",
    [
        "Tides",
        "What is a sample/specimen?",
        "Ἔλεγχος",
        "Café – “what’s it?”",
        "知識",
        'a "b" \\ c',
    ],
)
def test_can_be_downloaded_whatever_its_name(u, name):
    made = u.post("/api/sessions", json={"name": name})
    assert made.status_code == 200, made.text
    url = f"/api/sessions/{made.json()['session_id']}"
    letters = "".join(c for c in name if c.isalnum())
    for path in ("report.pdf", "records"):
        r = u.get(f"{url}/{path}")
        assert r.status_code == 200, path
        assert "".join(c for c in _name_of(r) if c.isalnum()).count(letters) == 1
    with tarfile.open(fileobj=io.BytesIO(r.content)) as archive:
        assert any(m.endswith("/state.json") for m in archive.getnames())


@pytest.mark.parametrize("letter", ["x", "Σ", "知"])
def test_one_too_long_is_refused_before_anything_is_made(u, letter):
    size = len(letter.encode())
    longest = letter * (200 // size)
    r = u.post("/api/sessions", json={"name": longest + letter})
    assert r.status_code == 422 and "too long" in r.json()["detail"]["user_message"]
    assert u.get("/api/sessions").json() == []
    # Nor is a file left, which would make a second try "already exists".
    assert not list(Path(get_registry()._data_dir).rglob(f"{longest}*"))
    # At the limit everything that carries the name still works.
    made = u.post("/api/sessions", json={"name": longest})
    assert made.status_code == 200, made.text
    assert u.get(f"/api/sessions/{made.json()['session_id']}/records").status_code == 200


_REMEMBER = """
const kept = {};
const localStorage = {
  getItem: (k) => (k in kept ? kept[k] : null),
  setItem: (k, v) => { kept[k] = String(v); },
  removeItem: (k) => { delete kept[k]; },
};
SOURCE
const out = {};
rememberTopic('Is it a/b?', 7);
out.reload = [localStorage.getItem('elenchus-current'), rememberedSession('Is it a/b?')];
// What the page does while it loads: the name is known, the number not yet.
rememberTopic('Is it a/b?', null);
out.loading = rememberedSession('Is it a/b?');
// Another topic, opened by its name alone, never gets this one's number.
rememberTopic('Other', null);
out.other = rememberedSession('Other');
rememberTopic(null, null);
out.left = Object.keys(kept);
kept['elenchus-current-session'] = 'not json';
out.damaged = rememberedSession('Other');
out.names = [
  "attachment; filename=\\"_.pdf\\"; filename*=UTF-8''%E7%9F%A5.pdf",
  'attachment; filename="plain.pdf"', null,
].map(downloadName);
console.log(JSON.stringify(out));
"""


@needs_node
def test_the_browser_remembers_a_topic_by_its_number():
    source = _between("function downloadName(", "function saveBlob(")
    out = _node(_REMEMBER.replace("SOURCE", source))
    assert out == {
        "reload": ["Is it a/b?", 7],
        "loading": 7,
        "other": None,
        "left": [],
        "damaged": None,
        "names": ["知.pdf", "plain.pdf", None],
    }
    assert "rememberTopic(current, currentSessionId); }, [current, currentSessionId]);" in INDEX
    assert json.dumps(INDEX).count("'elenchus-current'") == 4  # nobody else writes it


def test_every_download_is_named_through_the_one_helper():
    source = Path(srv.__file__).read_text(encoding="utf-8")
    assert source.count('"Content-Disposition"') == 1
    # The page too: whatever reads the header reads the encoded form first.
    read = INDEX.count("headers.get('Content-Disposition')")
    assert read == INDEX.count("downloadName(res.headers.get('Content-Disposition'))") == 2
