"""OIDC login (e.g. Pocket ID) with a signed session cookie.

Who may log in is decided by the identity provider (e.g. Pocket ID's allowed
user groups); every user it authenticates gets full access.
"""

from __future__ import annotations

import logging
import secrets
from typing import Any
from urllib.parse import quote

from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.middleware.sessions import SessionMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from .config import Oidc

log = logging.getLogger(__name__)

SESSION_COOKIE = "z2m_config_session"
SESSION_MAX_AGE = 7 * 24 * 3600  # seconds
PUBLIC_PREFIX = "/auth/"  # reachable without login


def current_user(request: Request) -> dict[str, str] | None:
    """The logged-in user, or None (also when authentication is disabled)."""
    return request.scope.get("session", {}).get("user")


def safe_next(path: str | None) -> str:
    """Redirect target after login: only local paths, no open redirect."""
    if path and path.startswith("/") and not path.startswith("//") and "\\" not in path:
        return path
    return "/"


class RequireLogin:
    """Pure ASGI middleware (does not buffer the SSE stream).

    Without a logged-in session, API requests get 401 and everything else is
    redirected to the login.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (scope["type"] != "http" or scope["path"].startswith(PUBLIC_PREFIX)
                or scope["session"].get("user")):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        if path.startswith("/api/"):
            response = JSONResponse({"detail": "not authenticated"}, status_code=401)
        else:
            response = RedirectResponse(f"/auth/login?next={quote(path)}")
        await response(scope, receive, send)


def install(app: FastAPI, cfg: Oidc) -> None:
    """Add login routes and require a logged-in session for everything else.

    Must be called before the static files are mounted at "/".
    """
    oauth = OAuth()
    client: Any = oauth.register(
        "oidc",
        server_metadata_url=f"{cfg.issuer}/.well-known/openid-configuration",
        client_id=cfg.client_id,
        client_secret=cfg.client_secret.get_secret_value(),
        client_kwargs={"scope": "openid profile email", "code_challenge_method": "S256"},
    )
    redirect_uri = f"{cfg.public_url}/auth/callback"
    router = APIRouter(prefix="/auth", include_in_schema=False)

    @router.get("/login")
    async def login(request: Request, next_: str = Query("/", alias="next")) -> RedirectResponse:
        request.session["next"] = safe_next(next_)
        return await client.authorize_redirect(request, redirect_uri)

    @router.get("/callback")
    async def callback(request: Request) -> RedirectResponse:
        try:
            token = await client.authorize_access_token(request)
        except OAuthError as e:
            log.warning("login failed: %s", e)
            raise HTTPException(400, f"login failed: {e.description or e.error}") from e
        info = token.get("userinfo")
        if not info:
            raise HTTPException(400, "login failed: no ID token")
        target = request.session.get("next", "/")
        request.session.clear()
        request.session["user"] = {
            "sub": info["sub"],
            "name": info.get("name") or info.get("preferred_username") or info.get("email")
                    or info["sub"],
        }
        log.info("login: %s (%s)", request.session["user"]["name"], info["sub"])
        return RedirectResponse(target, status_code=303)

    @router.get("/logout")
    async def logout(request: Request) -> HTMLResponse:
        # Only ends this app's session. Redirecting to "/" would log in again
        # right away through the identity provider's own session.
        request.session.clear()
        return HTMLResponse('<!doctype html><title>Logged out · z2m config</title>'
                            '<p>Logged out. <a href="/auth/login">Log in again</a></p>')

    app.include_router(router)
    app.add_middleware(RequireLogin)
    # Added last, so it runs first: RequireLogin reads the session.
    secret = cfg.session_secret.get_secret_value() if cfg.session_secret else secrets.token_urlsafe(32)
    app.add_middleware(SessionMiddleware, secret_key=secret, session_cookie=SESSION_COOKIE,
                       max_age=SESSION_MAX_AGE, same_site="lax",
                       https_only=cfg.public_url.startswith("https://"))
