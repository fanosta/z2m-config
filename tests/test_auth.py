from types import SimpleNamespace
from typing import Any

import pytest
from authlib.integrations.starlette_client import StarletteOAuth2App
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient

from z2m_config.app import create_app
from z2m_config.config import Oidc

OIDC = Oidc(issuer="https://id.example.com", client_id="abc", client_secret="xyz",
            public_url="http://testserver")
USERINFO = {"sub": "u1", "name": "Alice", "email": "alice@example.com"}


def fake_z2m() -> Any:
    # TestClient without a with-block does not run the lifespan, so MQTT is never started.
    return SimpleNamespace(connected=True, dry_run=False, base="zigbee2mqtt", info={})


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    async def authorize_redirect(self, request, redirect_uri=None, **kwargs):
        assert redirect_uri == "http://testserver/auth/callback"
        return RedirectResponse("https://id.example.com/authorize")

    async def authorize_access_token(self, request, **kwargs):
        return {"access_token": "t", "userinfo": USERINFO}

    monkeypatch.setattr(StarletteOAuth2App, "authorize_redirect", authorize_redirect)
    monkeypatch.setattr(StarletteOAuth2App, "authorize_access_token", authorize_access_token)
    return TestClient(create_app(fake_z2m(), OIDC), follow_redirects=False)


def test_requires_login(client: TestClient) -> None:
    assert client.get("/api/status").status_code == 401
    for path in ("/lights", "/app.css"):
        r = client.get(path)
        assert r.status_code == 307
        assert r.headers["location"] == f"/auth/login?next={path}"


def test_login_flow(client: TestClient) -> None:
    r = client.get("/auth/login", params={"next": "/thermostat"})
    assert r.headers["location"] == "https://id.example.com/authorize"
    r = client.get("/auth/callback", params={"code": "c", "state": "s"})
    assert r.status_code == 303
    assert r.headers["location"] == "/thermostat"
    r = client.get("/api/status")
    assert r.status_code == 200
    assert r.json()["user"] == {"sub": "u1", "name": "Alice"}
    assert client.get("/app.css").status_code == 200

    client.get("/auth/logout")
    assert client.get("/api/status").status_code == 401


@pytest.mark.parametrize("target", ["//evil.example", "https://evil.example", "/\\evil.example"])
def test_no_open_redirect(client: TestClient, target: str) -> None:
    client.get("/auth/login", params={"next": target})
    r = client.get("/auth/callback", params={"code": "c", "state": "s"})
    assert r.headers["location"] == "/"


def test_without_oidc() -> None:
    client = TestClient(create_app(fake_z2m()), follow_redirects=False)
    r = client.get("/api/status")
    assert r.status_code == 200
    assert r.json()["user"] is None
