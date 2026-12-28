"""Integration tests for the /api/auth/* and /api/admin/* routes.

Drives the FastAPI app via TestClient, exercising end-to-end flows
(invite → signup → login → access → logout). Uses a per-test temp
data directory so the platform DB is isolated.
"""

import contextlib
import logging
import os

import pytest
from fastapi.testclient import TestClient

# conftest.py sets ELENCHUS_DATA / API key / BCRYPT_ROUNDS before any
# elenchus.* import.
from elenchus import auth
from elenchus.db import get_registry
from elenchus.db import platform as pdb
from elenchus.server import app

logger = logging.getLogger(__name__)

_test_data_dir = os.environ["ELENCHUS_DATA"]

client = TestClient(app)


@pytest.fixture(autouse=True)
def _clean_state():
    """Reset platform state between tests. The lifespan migrations only
    run on first request when using TestClient — we run them
    explicitly here so the tables exist before the cleanup runs."""
    reg = get_registry()
    reg.migrate_platform()
    con = reg.platform_con()
    with reg.platform_lock:
        for table in ("auth_sessions", "magic_links", "invites", "sessions", "bases", "actors"):
            con.execute(f"DELETE FROM {table}")
    # Reset per-base cache too in case a prior test left stale handles.
    reg._handles.clear()  # type: ignore[attr-defined]
    # Reset the TestClient cookies between tests.
    client.cookies.clear()
    yield
    client.cookies.clear()
    # Remove per-base .duckdb files (flat + scoped). Keep platform.duckdb
    # since the registry holds its connection open across tests.
    for root, _dirs, files in os.walk(_test_data_dir):
        for f in files:
            if f.endswith(".duckdb") and f != "platform.duckdb":
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(root, f))
    bases_dir = os.path.join(_test_data_dir, "bases")
    if os.path.isdir(bases_dir):
        for sub in os.listdir(bases_dir):
            sub_path = os.path.join(bases_dir, sub)
            with contextlib.suppress(OSError):
                if os.path.isdir(sub_path) and not os.listdir(sub_path):
                    os.rmdir(sub_path)


def _make_admin() -> dict:
    """Create an admin actor and log in. Returns
    {actor_id, email, password, client (with auth cookie set)}."""
    con = get_registry().platform_con()
    actor_id = pdb.create_actor(
        con,
        kind="admin",
        email="admin@example.com",
        display_name="Admin",
        password_hash=auth.hash_password("admin-pw"),
    )
    r = client.post(
        "/api/auth/login",
        json={"email": "admin@example.com", "password": "admin-pw", "accept_terms": True},
    )
    assert r.status_code == 200, r.text
    return {
        "actor_id": actor_id,
        "email": "admin@example.com",
        "password": "admin-pw",
        "accept_terms": True,
    }


# ─── Login / logout ───────────────────────────────────────────────────


class TestLogin:
    def test_correct_credentials_set_cookie(self):
        _make_admin()
        # After login, client has the cookie set.
        assert auth.SESSION_COOKIE in client.cookies

    def test_wrong_password_401(self):
        _make_admin()
        client.cookies.clear()
        r = client.post(
            "/api/auth/login",
            json={"email": "admin@example.com", "password": "wrong", "accept_terms": True},
        )
        assert r.status_code == 401

    def test_unknown_email_401(self):
        r = client.post(
            "/api/auth/login",
            json={"email": "ghost@example.com", "password": "x", "accept_terms": True},
        )
        assert r.status_code == 401

    @pytest.mark.parametrize(
        "typed", ["Admin@Example.com", " admin@example.com ", "ADMIN@EXAMPLE.COM"]
    )
    def test_capitals_and_spaces_in_the_address_do_not_matter(self, typed):
        _make_admin()
        client.cookies.clear()
        r = client.post("/api/auth/login", json={"email": typed, "password": "admin-pw"})
        assert r.status_code == 200
        r = client.post("/api/auth/login", json={"email": typed, "password": "ADMIN-PW"})
        assert r.status_code == 401  # in the password they do

    def test_two_accounts_that_differ_in_capitals_only(self):
        """Possible in data from before this rule. Each is found as it is
        stored; a third way of writing it finds neither."""
        con = get_registry().platform_con()
        ids = {
            email: pdb.create_actor(
                con, kind="user", email=email, display_name=email, password_hash=None
            )
            for email in ("jo@example.org", "Jo@example.org")
        }
        for email, actor_id in ids.items():
            assert pdb.find_actor_by_email(con, email)["id"] == actor_id
        assert pdb.find_actor_by_email(con, "JO@example.org") is None
        assert pdb.find_actor_by_email(con, "  ") is None

    def test_mail_goes_to_the_address_on_the_account(self, monkeypatch):
        """What was typed only finds the account: the mail is sent to the
        address stored on it."""
        from elenchus import email_service

        _make_admin()
        sent = []
        monkeypatch.setattr(
            email_service, "deliver", lambda to, subject, body: sent.append((to, subject))
        )
        client.post("/api/auth/forgot-password", json={"email": " ADMIN@example.com"})
        client.post("/api/auth/magic-link", json={"email": "Admin@Example.com "})
        assert [to for to, _ in sent] == ["admin@example.com"] * 2


class TestLogout:
    def test_logout_revokes_session(self):
        _make_admin()
        # Hit a protected route — works.
        r = client.get("/api/auth/me")
        assert r.status_code == 200
        # Logout.
        r = client.post("/api/auth/logout")
        assert r.status_code == 200
        # Hit a protected route — 401.
        client.cookies.clear()
        r = client.get("/api/auth/me")
        assert r.status_code == 401

    def test_logout_without_session_is_idempotent(self):
        client.cookies.clear()
        r = client.post("/api/auth/logout")
        assert r.status_code == 200


# ─── /api/auth/me ─────────────────────────────────────────────────────


class TestMe:
    def test_returns_actor_fields(self):
        _make_admin()
        r = client.get("/api/auth/me")
        assert r.status_code == 200
        data = r.json()
        assert data["email"] == "admin@example.com"
        assert data["kind"] == "admin"

    def test_401_without_cookie(self):
        client.cookies.clear()
        r = client.get("/api/auth/me")
        assert r.status_code == 401


# ─── Signup via invite ────────────────────────────────────────────────


class TestSignup:
    def test_end_to_end_invite_then_signup(self):
        _make_admin()
        # Create an invite for a new user.
        r = client.post(
            "/api/admin/invites",
            json={"role": "user", "intended_email": "new@example.com"},
        )
        assert r.status_code == 200, r.text
        token = r.json()["token"]

        # Logout admin.
        client.post("/api/auth/logout")
        client.cookies.clear()

        # Sign up with the invite.
        r = client.post(
            "/api/auth/signup",
            json={
                "token": token,
                "display_name": "New User",
                "password": "user-pw",
                "accept_terms": True,
            },
        )
        assert r.status_code == 200
        data = r.json()
        assert data["role"] == "user"
        # The signup set a session cookie.
        assert auth.SESSION_COOKIE in client.cookies

        # The new user can hit /me.
        r = client.get("/api/auth/me")
        assert r.status_code == 200
        assert r.json()["email"] == "new@example.com"

    def test_an_address_that_has_an_account_is_refused_however_it_is_written(self):
        _make_admin()
        r = client.post(
            "/api/admin/invites", json={"role": "judge", "intended_email": "Admin@Example.com"}
        )
        body = {"token": r.json()["token"], "display_name": "Twice", "password": "a-long-password"}
        r = client.post("/api/auth/signup", json={**body, "accept_terms": True})
        assert r.status_code == 409

    def test_signup_with_invalid_token_400(self):
        client.cookies.clear()
        r = client.post(
            "/api/auth/signup",
            json={"token": "bogus", "display_name": "X", "password": "pw", "accept_terms": True},
        )
        assert r.status_code == 400


# ─── Change password ─────────────────────────────────────────────────


class TestChangePassword:
    def test_change_succeeds_and_keeps_session(self):
        _make_admin()
        r = client.post(
            "/api/auth/change-password",
            json={"old_password": "admin-pw", "new_password": "new-pw"},
        )
        assert r.status_code == 200
        # Cookie should still work (server issued a fresh session).
        r2 = client.get("/api/auth/me")
        assert r2.status_code == 200

    def test_wrong_old_password_400(self):
        _make_admin()
        r = client.post(
            "/api/auth/change-password",
            json={"old_password": "wrong", "new_password": "x"},
        )
        assert r.status_code == 400

    def test_unauthenticated_401(self):
        client.cookies.clear()
        r = client.post(
            "/api/auth/change-password",
            json={"old_password": "x", "new_password": "y"},
        )
        assert r.status_code == 401


# ─── Magic links ──────────────────────────────────────────────────────


class TestMagicLinkRoutes:
    def test_request_returns_200_regardless_of_email(self):
        # Don't leak whether the email is registered.
        client.cookies.clear()
        r = client.post("/api/auth/magic-link", json={"email": "ghost@example.com"})
        assert r.status_code == 200

    def test_consume_unknown_token_400(self):
        client.cookies.clear()
        r = client.get("/api/auth/magic/nonexistent")
        assert r.status_code == 400

    def test_full_magic_link_flow(self):
        _make_admin()
        client.post("/api/auth/logout")
        client.cookies.clear()

        # Request a magic link for an existing actor.
        token = auth.issue_magic_link("admin@example.com")

        # Consume it.
        r = client.get(f"/api/auth/magic/{token}")
        assert r.status_code == 200
        # Cookie set.
        assert auth.SESSION_COOKIE in client.cookies
        # And /me works.
        r = client.get("/api/auth/me")
        assert r.status_code == 200


# ─── Admin: invites ───────────────────────────────────────────────────


class TestAdminInvites:
    def test_non_admin_cannot_create(self):
        # Create a non-admin user via invite.
        admin = _make_admin()
        r = client.post(
            "/api/admin/invites",
            json={"role": "user", "intended_email": "u@example.com"},
        )
        token = r.json()["token"]
        client.post("/api/auth/logout")
        client.cookies.clear()

        client.post(
            "/api/auth/signup",
            json={"token": token, "display_name": "U", "password": "pw", "accept_terms": True},
        )
        # Now logged in as user — should not be able to create invites.
        r = client.post("/api/admin/invites", json={"role": "user"})
        assert r.status_code == 403
        _ = admin  # silence unused-var

    def test_unauthenticated_admin_routes_return_401(self):
        client.cookies.clear()
        r = client.post("/api/admin/invites", json={"role": "user"})
        assert r.status_code == 401

    def test_list_invites(self):
        _make_admin()
        client.post("/api/admin/invites", json={"role": "user"})
        client.post("/api/admin/invites", json={"role": "judge"})
        r = client.get("/api/admin/invites")
        assert r.status_code == 200
        invites = r.json()["invites"]
        assert len(invites) >= 2

    def test_an_unknown_field_is_refused(self):
        """`email` for `intended_email` used to be dropped silently — the
        invite went out with no address and the list showed none."""
        _make_admin()
        r = client.post("/api/admin/invites", json={"role": "admin", "email": "s@example.org"})
        assert r.status_code == 422
        assert all(
            i["intended_email"] != "s@example.org"
            for i in client.get("/api/admin/invites").json()["invites"]
        )

    def test_a_consumed_invite_keeps_its_recipient_in_the_list(self):
        _make_admin()
        token = client.post(
            "/api/admin/invites", json={"role": "judge", "intended_email": "kept@example.org"}
        ).json()["token"]
        peek = client.get(f"/api/auth/invites/{token}").json()
        assert peek["needs_email"] is False  # the form won't ask for one
        client.post("/api/auth/logout")
        client.cookies.clear()
        r = client.post(
            "/api/auth/signup",
            json={"token": token, "display_name": "K", "password": "pw", "accept_terms": True},
        )
        assert r.status_code == 200, r.text
        client.post("/api/auth/logout")
        client.cookies.clear()
        client.post(
            "/api/auth/login",
            json={"email": "admin@example.com", "password": "admin-pw", "accept_terms": True},
        )
        row = next(
            i for i in client.get("/api/admin/invites").json()["invites"] if i["token"] == token
        )
        assert row["consumed_at"] and row["intended_email"] == "kept@example.org"

    def test_revoke_invite(self):
        _make_admin()
        r = client.post("/api/admin/invites", json={"role": "user"})
        token = r.json()["token"]
        r = client.delete(f"/api/admin/invites/{token}")
        assert r.status_code == 200
        # Replay revoke returns 404 (already revoked, can't re-revoke).
        r = client.delete(f"/api/admin/invites/{token}")
        assert r.status_code == 404

    def test_invalid_role_400(self):
        _make_admin()
        r = client.post("/api/admin/invites", json={"role": "superuser"})
        assert r.status_code == 400


class TestAdminUsers:
    def test_list_users(self):
        _make_admin()
        r = client.get("/api/admin/users")
        assert r.status_code == 200
        users = r.json()["users"]
        assert len(users) == 1
        assert users[0]["email"] == "admin@example.com"
        # password_hash never leaks
        assert "password_hash" not in users[0]

    def test_non_admin_forbidden(self):
        _make_admin()
        r = client.post(
            "/api/admin/invites", json={"role": "user", "intended_email": "x@example.com"}
        )
        token = r.json()["token"]
        client.post("/api/auth/logout")
        client.cookies.clear()
        client.post(
            "/api/auth/signup",
            json={"token": token, "display_name": "X", "password": "pw", "accept_terms": True},
        )
        r = client.get("/api/admin/users")
        assert r.status_code == 403
