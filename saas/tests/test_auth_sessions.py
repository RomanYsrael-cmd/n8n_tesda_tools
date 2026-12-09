from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import saas.auth as auth_module
from saas.auth import AuthService


class FakeDatabase:
    def __init__(self):
        self.active = True
        self.session_id = None
        self.revoked = False

    def user_for_token(self, uid, email, name, admin_email):
        return {"id": 7, "firebase_uid": uid, "email": email.lower(), "display_name": name,
                "role": "user", "status": "active"}

    def create_session(self, user_id, session_id, expires_at):
        assert user_id == 7
        assert expires_at > datetime.now(UTC)
        self.session_id = session_id

    def session_user(self, session_id, user_id):
        if self.active and session_id == self.session_id and user_id == 7:
            return {"id": 7, "firebase_uid": "firebase-user", "email": "trainer@example.org",
                    "display_name": "Trainer", "role": "user"}
        return None

    def revoke_session(self, session_id, user_id):
        self.revoked = session_id == self.session_id and user_id == 7
        if self.revoked:
            self.active = False


def _request(cookie: str | None = None) -> Request:
    headers = []
    if cookie:
        headers.append((b"cookie", f"tesda_session={cookie}".encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "GET", "scheme": "https", "path": "/app", "raw_path": b"/app",
        "query_string": b"", "headers": headers, "server": ("tools.romanlms.com", 443),
        "client": ("127.0.0.1", 12345),
    }
    return Request(scope)


def _service(monkeypatch, db: FakeDatabase) -> AuthService:
    monkeypatch.setattr(auth_module.firebase_admin, "_apps", {})
    monkeypatch.setattr(auth_module.firebase_admin, "initialize_app", lambda *args, **kwargs: object())
    monkeypatch.setattr(auth_module.credentials, "Certificate", lambda _path: object())
    cfg = SimpleNamespace(session_secret="a" * 48, firebase_service_account_path="/fake/firebase.json",
                          firebase_project_id="tesda-test", admin_email="admin@example.org")
    return AuthService(cfg, db)


def test_login_creates_a_database_backed_session_and_logout_revokes_it(monkeypatch):
    db = FakeDatabase()
    service = _service(monkeypatch, db)
    monkeypatch.setattr(auth_module.auth, "verify_id_token", lambda _token, check_revoked: {
        "uid": "firebase-user", "email": "trainer@example.org", "email_verified": True, "name": "Trainer",
    })

    cookie = service.exchange("synthetic-firebase-token")
    identity = service.current(_request(cookie))

    assert identity is not None
    assert identity.uid == "firebase-user"
    assert identity.email == "trainer@example.org"
    service.logout(_request(cookie))
    assert db.revoked
    assert service.current(_request(cookie), required=False) is None


def test_unverified_firebase_email_is_rejected(monkeypatch):
    db = FakeDatabase()
    service = _service(monkeypatch, db)
    monkeypatch.setattr(auth_module.auth, "verify_id_token", lambda _token, check_revoked: {
        "uid": "firebase-user", "email": "trainer@example.org", "email_verified": False,
    })

    with pytest.raises(HTTPException) as exc:
        service.exchange("synthetic-firebase-token")

    assert exc.value.status_code == 403
    assert db.session_id is None


def test_a_revoked_or_expired_database_session_is_rejected(monkeypatch):
    db = FakeDatabase()
    service = _service(monkeypatch, db)
    sid = UUID("a888574e-9643-4eeb-9a76-bfcbe17d2205")
    db.session_id = sid
    token = service.signer.dumps({"sid": str(sid), "id": 7, "uid": "firebase-user",
                                  "email": "trainer@example.org", "name": "Trainer", "role": "user"})
    db.active = False

    with pytest.raises(HTTPException) as exc:
        service.current(_request(token))

    assert exc.value.status_code == 401
