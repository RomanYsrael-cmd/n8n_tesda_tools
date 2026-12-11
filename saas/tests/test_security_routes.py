from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import saas.router as router_module


class FakeDatabase:
    def __init__(self, _url: str):
        self.job_lookups: list[tuple[str, int | None]] = []

    def job(self, job_id: str, user_id: int | None = None):
        self.job_lookups.append((job_id, user_id))
        return None


class FakeAuthService:
    COOKIE = "tesda_session"

    def __init__(self, _cfg, _db):
        self.logout_calls = 0

    def current(self, request, required: bool = True):
        if request.cookies.get(self.COOKIE) == "synthetic-session":
            return SimpleNamespace(id=42, uid="synthetic-user", email="test@example.org", role="user")
        if required:
            raise HTTPException(401, "Sign in required")
        return None

    def exchange(self, _id_token: str) -> str:
        return "synthetic-session"

    def logout(self, _request) -> None:
        self.logout_calls += 1


class FakeObjectStore:
    def __init__(self, _cfg):
        self.uploads: list[tuple[str, bytes, str]] = []

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        self.uploads.append((key, data, content_type))

    def health(self) -> bool:
        return True


def _client(monkeypatch) -> tuple[TestClient, FakeDatabase, FakeAuthService, FakeObjectStore]:
    cfg = SimpleNamespace(
        public_url="https://tools.romanlms.com",
        firebase_web_api_key="public-test-key",
        firebase_project_id="tesda-test-project",
        database_url="postgresql://test",
        admin_email="admin@example.org",
    )
    created: dict[str, object] = {}

    def database_factory(url):
        created["database"] = FakeDatabase(url)
        return created["database"]

    def auth_factory(config, database):
        created["auth"] = FakeAuthService(config, database)
        return created["auth"]

    def store_factory(config):
        created["store"] = FakeObjectStore(config)
        return created["store"]

    monkeypatch.setattr(router_module, "load_config", lambda: cfg)
    monkeypatch.setattr(router_module, "SaaSDatabase", database_factory)
    monkeypatch.setattr(router_module, "AuthService", auth_factory)
    monkeypatch.setattr(router_module, "ObjectStore", store_factory)

    app = FastAPI()
    router_module.install_saas(app)
    client = TestClient(app, base_url="https://tools.romanlms.com")
    return client, created["database"], created["auth"], created["store"]


def test_login_page_and_static_asset_have_production_security_headers(monkeypatch):
    client, *_ = _client(monkeypatch)

    page = client.get("/login")
    asset = client.get("/saas-static/auth.js")

    assert page.status_code == 200
    assert "/saas-static/auth.js" in page.text
    assert asset.status_code == 200
    assert "Strict-Transport-Security" in page.headers
    assert page.headers["X-Content-Type-Options"] == "nosniff"
    assert page.headers["Content-Security-Policy"].find("frame-ancestors 'none'") >= 0


def test_untrusted_host_is_rejected(monkeypatch):
    client, *_ = _client(monkeypatch)

    response = client.get("/login", headers={"Host": "untrusted.example"})

    assert response.status_code == 400


def test_session_cookie_is_secure_http_only_and_same_site(monkeypatch):
    client, *_ = _client(monkeypatch)

    response = client.post(
        "/auth/session",
        headers={"Origin": "https://tools.romanlms.com"},
        json={"idToken": "synthetic-firebase-token"},
    )

    cookie = response.headers["set-cookie"].lower()
    assert response.status_code == 200
    assert "tesda_session=synthetic-session" in cookie
    assert "secure" in cookie
    assert "httponly" in cookie
    assert "samesite=lax" in cookie


def test_cross_origin_logout_is_rejected_before_session_mutation(monkeypatch):
    client, _, auth, _ = _client(monkeypatch)

    response = client.post("/auth/logout", headers={"Origin": "https://attacker.example"})

    assert response.status_code == 403
    assert auth.logout_calls == 0


def test_protected_job_route_requires_session_and_scopes_lookup_to_user(monkeypatch):
    client, db, _, _ = _client(monkeypatch)

    unauthorized = client.get("/app/jobs/synthetic-job")
    client.cookies.set("tesda_session", "synthetic-session")
    missing_job = client.get("/app/jobs/synthetic-job")

    assert unauthorized.status_code == 401
    assert missing_job.status_code == 404
    assert db.job_lookups == [("synthetic-job", 42)]


def test_invalid_upload_is_rejected_before_object_storage(monkeypatch):
    client, _, _, store = _client(monkeypatch)
    client.cookies.set("tesda_session", "synthetic-session")

    response = client.post(
        "/app/jobs",
        headers={"Origin": "https://tools.romanlms.com"},
        data={"tool": "module"},
        files={"syllabus": ("not-a-docx.txt", b"synthetic invalid document")},
    )

    assert response.status_code == 400
    assert store.uploads == []
