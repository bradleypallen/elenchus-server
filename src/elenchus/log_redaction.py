"""Keep credentials out of the request log.

The web server writes one line per request to the application's log, with
the address as it was requested. Since December 2026 no link the application
makes puts its credential there (`link_codes.py`), but links made before
did — `GET /?p=<token> HTTP/1.1" 200` — and still work, and so does a request
with the code in its path. A log is kept for the length of the study (`deploy/rootless-vm.md`, §8). A participant's
page link never changes, so a kept log would otherwise hold a working key to
every participant's page; sign-in and invitation links are shorter-lived,
but are credentials while they last.

This module replaces those credentials with `<token>` before the line is
written, and keeps the rest of the line: which kind of link was opened,
when, and with what result.

What counts as a credential in an address:

- the value of a query parameter the page reads a token from
  (`QUERY_KEYS`: `?p=`, `?consent=`, `?study=`, `?token=`, `?reset=`);
- the path segment after a prefix whose routes take a token
  (`PATH_PREFIXES`), when it has the shape of a token (`TOKEN_SHAPE`).
  The shape test is what tells `/api/study/<token>` from
  `/api/study/session`.

`tests/test_log_redaction.py` binds both lists to the application:
- every route with a `{token}` in its path must be covered;
- every query parameter the page reads must be in `QUERY_KEYS`, or be named
  in the test as not a credential.

**A new route that takes a credential in its path goes into
`PATH_PREFIXES`**, which is also where `link_codes.py` puts a code back.

Only the request log is filtered (the `uvicorn.access` logger); the
application's own loggers never write a token. A web server in front keeps
its own log of the same addresses, which nothing here can mask: that is
what `link_codes.py` is for.
"""

from __future__ import annotations

import logging
import re

MARK = "<token>"

#: Query parameters whose value is a credential: the keys `index.html` reads
#: a token from (`url.searchParams.get(...)`).
QUERY_KEYS = frozenset({"p", "consent", "study", "token", "reset"})

#: Paths whose next segment is a credential (the routes with `{token}`).
PATH_PREFIXES = (
    "/api/admin/invites/",
    "/api/admin/study/tokens/",
    "/api/auth/invites/",
    "/api/auth/magic/",
    "/api/consent/",
    "/api/participant/",
    "/api/study/",
)

#: What a token looks like: `secrets.token_urlsafe(32)` gives 43 characters
#: of this alphabet. Route words under the prefixes (`session`,
#: `instruments`) are far shorter.
TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_-]{16,}")

_QUERY = re.compile(r"(?P<lead>[?&])(?P<key>[^=&#]+)=(?P<value>[^&#]*)")

#: The logger the web server writes its request lines to.
ACCESS_LOGGER = "uvicorn.access"


def redact_path(text: str) -> str:
    """`text` with every credential in it replaced by `MARK`. Text that
    carries none comes back unchanged."""
    path, sep, query = text.partition("?")
    for prefix in PATH_PREFIXES:
        start = path.find(prefix)
        if start < 0:
            continue
        rest_at = start + len(prefix)
        segment, slash, tail = path[rest_at:].partition("/")
        if TOKEN_SHAPE.fullmatch(segment):
            path = path[:rest_at] + MARK + slash + tail
        break
    if sep:

        def _mask(m: re.Match) -> str:
            if m.group("key") in QUERY_KEYS and m.group("value"):
                return f"{m.group('lead')}{m.group('key')}={MARK}"
            return m.group(0)

        query = _QUERY.sub(_mask, sep + query)[1:]
    return path + sep + query


class RedactCredentials(logging.Filter):
    """Masks credentials in a request-log record before it is written. It
    never drops a record and never raises."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.args, tuple) and record.args:
                record.args = tuple(
                    redact_path(a) if isinstance(a, str) else a for a in record.args
                )
            elif isinstance(record.msg, str) and not record.args:
                record.msg = redact_path(record.msg)
        except Exception:  # a fault here must not cost a request its log line
            pass
        return True


def install(logger_name: str = ACCESS_LOGGER) -> None:
    """Put the filter on the request logger, once. Called from the
    server's lifespan, which runs after the web server has configured
    its logging, however it was started."""
    logger = logging.getLogger(logger_name)
    if not any(isinstance(f, RedactCredentials) for f in logger.filters):
        logger.addFilter(RedactCredentials())
