"""
client.py — per-actor HTTP client + step recorder for the simulation.

Each simulated actor (the researcher, each participant, each judge)
gets its own `SimClient`, which wraps a FastAPI `TestClient` with an
isolated cookie jar — the stand-in for a separate browser session.
Every request is timed and recorded as a `StepRecord` on a shared
`Recorder`, which is what the report renderer reads.

`TestClient` runs the full ASGI app — real routing, real auth, real
DuckDB, real cookies — over an in-process transport. It is "real HTTP"
in every sense except the TCP socket, which is exactly what makes the
harness CI-able without port management while still exercising the
integration surface.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import anyio.from_thread
from fastapi.testclient import TestClient

# The event loop every `SimClient` sends its requests on while
# `one_event_loop()` is open — see there.
_shared_portal = None


@contextmanager
def one_event_loop() -> Iterator[None]:
    """Run every `SimClient` made inside the block on one event loop, as a
    server does (uvicorn runs one).

    Left to itself, a `TestClient` used without `with` starts an event loop
    of its own for every request. The opponent builds its asynchronous
    provider client once, and that client's connections belong to the loop
    of the request that first used it: on every later request, on another
    loop, its first attempt failed with "Connection error" and the
    connection it held was left open at the provider. With the real model
    every call took two requests, and two runs at once reached the key's
    limit on concurrent connections (HTTP 429, then 503 for the turn)."""
    global _shared_portal
    with anyio.from_thread.start_blocking_portal() as portal:
        _shared_portal = portal
        try:
            yield
        finally:
            _shared_portal = None


@dataclass
class StepRecord:
    """One recorded interaction. `ok` is the 2xx test; the report's
    problems list is every record where `ok` is False and the caller
    didn't mark the non-2xx as expected.

    Access probes (`is_probe=True`) invert the usual semantics: a
    *correctly denied* request (the expected non-2xx) sets `ok=True`,
    and a request that should have been denied but wasn't sets
    `ok=False` — which is precisely a security finding, so the normal
    problems filter catches it. `expect` is the human-readable set of
    accepted statuses for the timeline."""

    actor: str
    action: str
    method: str
    path: str
    status: int
    latency_ms: int
    ok: bool
    note: str = ""
    expected_non_2xx: bool = False
    is_probe: bool = False
    expect: str = ""


@dataclass
class Recorder:
    steps: list[StepRecord] = field(default_factory=list)

    def record(self, step: StepRecord) -> None:
        self.steps.append(step)


def _safe_json(resp) -> Any:
    try:
        return resp.json()
    except Exception:
        return None


class SimClient:
    """A single actor's HTTP session against the app under test."""

    def __init__(self, name: str, app, recorder: Recorder):
        self.name = name
        # https, so that a session cookie marked `Secure` comes back:
        # with `SESSION_COOKIE_SECURE=true` (any production instance) a
        # plain-http client is signed out again by its very next request,
        # and the whole run reads as a wall of 401s.
        self._tc = TestClient(app, base_url="https://testserver")
        if _shared_portal is not None:
            # TestClient sends on `self.portal` when it is set (it is what
            # `with TestClient(app)` sets, without running the lifespan here).
            self._tc.portal = _shared_portal
        self._rec = recorder

    def set_session_cookie(self, token: str) -> None:
        from .. import auth

        self._tc.cookies.set(auth.SESSION_COOKIE, token)

    def session_token(self) -> str | None:
        """The session token currently in this client's cookie jar (set
        by login/signup/token-consume). Used to test that a revoked
        token stops working."""
        from .. import auth

        return self._tc.cookies.get(auth.SESSION_COOKIE)

    def request(
        self,
        method: str,
        path: str,
        *,
        action: str,
        json: Any = None,
        note: str = "",
        expect_non_2xx: bool = False,
    ) -> tuple[int, Any]:
        t0 = time.monotonic()
        resp = self._tc.request(method, path, json=json)
        dt = int((time.monotonic() - t0) * 1000)
        ok = 200 <= resp.status_code < 300
        self._rec.record(
            StepRecord(
                actor=self.name,
                action=action,
                method=method,
                path=path,
                status=resp.status_code,
                latency_ms=dt,
                ok=ok,
                note=note,
                expected_non_2xx=expect_non_2xx,
            )
        )
        return resp.status_code, _safe_json(resp)

    def probe(
        self,
        method: str,
        path: str,
        *,
        action: str,
        expect,
        json: Any = None,
        note: str = "",
    ) -> tuple[int, Any]:
        """An access-control probe. `expect` is the status (int) or
        statuses (iterable) that count as the *correct* outcome. The
        recorded step's `ok` reflects whether the actual status matched
        — so a request that should be denied (e.g. expect=404) but
        returns 200 records `ok=False` and surfaces as a problem."""
        accepted = {expect} if isinstance(expect, int) else set(expect)
        t0 = time.monotonic()
        resp = self._tc.request(method, path, json=json)
        dt = int((time.monotonic() - t0) * 1000)
        matched = resp.status_code in accepted
        self._rec.record(
            StepRecord(
                actor=self.name,
                action=action,
                method=method,
                path=path,
                status=resp.status_code,
                latency_ms=dt,
                ok=matched,
                note=note,
                is_probe=True,
                expect="|".join(str(s) for s in sorted(accepted)),
            )
        )
        return resp.status_code, _safe_json(resp)

    def get(self, path: str, **kw) -> tuple[int, Any]:
        return self.request("GET", path, **kw)

    def post(self, path: str, json: Any = None, **kw) -> tuple[int, Any]:
        return self.request("POST", path, json=json, **kw)

    def put(self, path: str, json: Any = None, **kw) -> tuple[int, Any]:
        return self.request("PUT", path, json=json, **kw)

    def delete(self, path: str, **kw) -> tuple[int, Any]:
        return self.request("DELETE", path, **kw)
