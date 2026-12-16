"""Keep the codes in links out of every address a server sees.

Each link the application hands out carries a code that is a credential: a
participant's own page, a session, a consent form, an invitation, a password
reset, a login link. An address is written down in places nobody here
controls: the request log of the web server in front, whatever that log is
copied to, a proxy on the way. `log_redaction.py` masks the codes in the
application's own log and can do nothing about those.

So the code is not part of the address a server is asked for:

- **In the link** it comes after a `#`: `/#p=<code>`. A browser keeps that
  part to itself; what it asks the server for is `/`.
- **When the page uses it** it goes in a request header (`HEADER`), and the
  address has `PLACEHOLDER` where the code would be:
  `GET /api/participant/~/material`. The usual request logs do not write
  down request headers.

The routes themselves are unchanged: `CodeFromHeader` puts the code back
into the path before a request is routed, in a copy, so that the web
server's own log line keeps the placeholder. It does so for every route
whose path takes a code (`log_redaction.PATH_PREFIXES`, which a test binds
to the application's routes).

Links made before this (`/?p=<code>`, and an address with the code in its
path) still work, because a participant may hold one: the page moves such a
code behind the `#` as soon as it has read it.

**A new link that carries a credential goes behind the `#`** (`link`), and
the page sends its code with `withCode`, never in an address.
"""

from __future__ import annotations

from .log_redaction import PATH_PREFIXES, TOKEN_SHAPE

HEADER = "X-Elenchus-Code"
PLACEHOLDER = "~"

#: What may stand before the `=` in a link: which kind of link it is. The
#: page reads the same names (`LINK_KINDS` in `index.html`).
KINDS = ("p", "study", "consent", "token", "reset", "login")

_HEADER_KEY = HEADER.lower().encode("ascii")


def link(base_url: str, kind: str, code: str) -> str:
    """The link to hand out. `base_url` may be empty, for a link shown
    without its address."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind of link: {kind}")
    return f"{(base_url or '').rstrip('/')}/#{kind}={code}"


def with_code(scope: dict) -> dict:
    """`scope` with the code from the header in its path, as a copy; or
    `scope` itself when there is nothing to put there."""
    path = scope.get("path", "")
    for prefix in PATH_PREFIXES:
        if not path.startswith(prefix):
            continue
        segment, slash, tail = path[len(prefix) :].partition("/")
        if segment != PLACEHOLDER:
            return scope
        code = next((v for k, v in scope.get("headers", ()) if k == _HEADER_KEY), b"")
        code = code.decode("latin-1").strip()
        # Only something shaped like a code: a header must not be able to
        # name another route.
        if not TOKEN_SHAPE.fullmatch(code):
            return scope
        path = f"{prefix}{code}{slash}{tail}"
        return {**scope, "path": path, "raw_path": path.encode("utf-8")}
    return scope


class CodeFromHeader:
    """ASGI middleware: `with_code` for every HTTP request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope = with_code(scope)
        await self.app(scope, receive, send)
