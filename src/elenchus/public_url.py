"""
public_url.py — the address people reach this instance at, for the links
the server itself writes.

Links the *browser* builds — a participant's page, an invitation copied
from the dashboard — use the address in the browser's own address bar and
are always right. Links the *server* writes into mail (an invitation, a
login link, a password reset) have no browser to ask. By default they
begin with the address the request arrived at (`request.base_url`), which
is right when the web server in front passes on the visitor's `Host` and
`X-Forwarded-Proto`, and wrong — `http://127.0.0.1:8080/…` — when it does
not. `ELENCHUS_PUBLIC_URL` states the address outright, for a host whose
web server the operator does not configure.

A value that is not a usable address is never used: the request's own
address stands in, `problem()` says what is wrong in a sentence, and the
server's startup check (`server._check_public_url`) logs it at ERROR and
raises an alert, because nothing else would show it until a link failed.

The module imports nothing of the platform.
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit

ENV = "ELENCHUS_PUBLIC_URL"


class PublicURLError(ValueError):
    """`ELENCHUS_PUBLIC_URL` is set to something that cannot be the start
    of a link. The message is a sentence for the person who set it."""


def parse(raw: str) -> str:
    """Return `raw` as the start of a link — scheme, host, an optional
    port and path, no trailing slash — or raise `PublicURLError`."""
    value = (raw or "").strip()
    if not value:
        raise PublicURLError(f"{ENV} is empty.")
    if any(c.isspace() for c in value):
        raise PublicURLError(f"{ENV} must be one address with no spaces in it.")
    try:
        parts = urlsplit(value)
        port = parts.port  # raises ValueError for a port that is not a number in range
    except ValueError:
        raise PublicURLError(f"{ENV} is not a web address this server can read.") from None
    if parts.scheme.lower() not in ("https", "http"):
        raise PublicURLError(
            f"{ENV} must begin with https:// (or http://), for example https://study.example.org."
        )
    if not parts.hostname:
        raise PublicURLError(
            f"{ENV} names no host: it should look like https://study.example.org."
        )
    if parts.username is not None or parts.password is not None:
        raise PublicURLError(f"{ENV} must not carry a user name or password.")
    if parts.query or parts.fragment:
        raise PublicURLError(f"{ENV} must not carry a query (?…) or a fragment (#…).")
    host = parts.hostname
    if ":" in host:  # an IPv6 literal goes back into its brackets
        host = f"[{host}]"
    netloc = host if port is None else f"{host}:{port}"
    return f"{parts.scheme.lower()}://{netloc}{parts.path.rstrip('/')}"


def status() -> dict:
    """What the setting says now: `configured` (the address in use, or
    None), `problem` (a sentence when the setting is set but unusable)
    and `set` (whether the variable has any value at all). Read from the
    environment at each call."""
    raw = os.environ.get(ENV, "")
    if not raw.strip():
        return {"set": False, "configured": None, "problem": None}
    try:
        return {"set": True, "configured": parse(raw), "problem": None}
    except PublicURLError as e:
        return {"set": True, "configured": None, "problem": str(e)}


def configured() -> str | None:
    """The address `ELENCHUS_PUBLIC_URL` states, or None when it is unset
    or unusable."""
    return status()["configured"]


def problem() -> str | None:
    """A sentence saying what is wrong with the setting, or None."""
    return status()["problem"]


def base_url(request) -> str:
    """The start of a link the server writes while answering `request`:
    the configured address, else the address the request arrived at."""
    return configured() or str(request.base_url).rstrip("/")
