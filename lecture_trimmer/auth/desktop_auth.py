"""Google desktop OAuth on loopback, with gateway allowlist authorization."""
from __future__ import annotations

import json
import os
import secrets
import time
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse

from lecture_trimmer.auth.access_control import AuthService, make_private_server
from lecture_trimmer.integrations.gateway import GatewaySession


@dataclass(frozen=True)
class DesktopSettings:
    base_url: str
    client_id: str
    client_secret: str = field(repr=False)
    credentials_file: str = ""
    session_seconds: int = 28800

    @classmethod
    def from_file(cls, root, port):
        explicit = os.getenv("TRIMMER_DESKTOP_OAUTH_FILE", "")
        files = [Path(explicit)] if explicit else list(Path(root).glob("client_secret*.json"))
        if len(files) != 1:
            raise ValueError("Set TRIMMER_DESKTOP_OAUTH_FILE to the Desktop OAuth JSON file; see docs/DESKTOP_SETUP.md.")
        path = files[0] if files[0].is_absolute() else Path(root) / files[0]
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))["installed"]
            settings = cls(f"http://127.0.0.1:{port}", data["client_id"], data["client_secret"], str(path.resolve()))
        except (OSError, ValueError, KeyError, TypeError):
            raise ValueError("Use the downloaded Desktop app OAuth JSON, not a Web client or service account.") from None
        settings.validate()
        return settings

    def validate(self):
        parsed = urlsplit(self.base_url)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port or
                parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
            raise ValueError("Desktop authentication must bind to http://127.0.0.1:<port>")
        if not self.client_id.endswith(".apps.googleusercontent.com") or not self.client_secret:
            raise ValueError("Desktop OAuth client ID and secret are missing")
        if not 300 <= self.session_seconds <= 86400:
            raise ValueError("Session lifetime must be 300–86400 seconds")


class EmailDomain:
    """Optional first filter before the gateway allowlist: one email domain, or any if empty."""
    def __init__(self, domain=None):
        value = os.getenv("TRIMMER_ALLOWED_EMAIL_DOMAIN", "") if domain is None else domain
        self.domain = value.strip().lower().lstrip("@")

    def allowed(self, email):
        return not self.domain or email.rsplit("@", 1)[-1].lower() == self.domain


DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.readonly"


class DesktopAuthService(AuthService):
    secure_cookies = False  # Only this strictly loopback-bound desktop mode uses HTTP.
    desktop = True
    # Sign-in asks for identity only. Google blocks an unverified app's sign-in outright when it
    # asks for the restricted Drive scope (seen 2026-10-19), so updates cannot read a restricted
    # Drive folder with the user's own account; drive_token() then stays empty.
    scopes = "openid email"
    offline = False

    def __init__(self, settings, *, clock=time.time, token_verifier=None, proxy_factory=GatewaySession, allowed_domain=None):
        settings.validate()
        super().__init__(settings, EmailDomain(allowed_domain), clock=clock, token_verifier=token_verifier)
        port = urlsplit(settings.base_url).port
        self.cookie_name = f"trimmer_desktop_session_{port}"
        self.flow_cookie_name = f"trimmer_desktop_login_{port}"
        self.proxy_factory = proxy_factory
        self._desktop_sessions = {}

    def _prune(self):
        super()._prune()
        for key, (_, proxy, expiry, _) in list(self._desktop_sessions.items()):
            if expiry <= self.clock():
                proxy.close()
                del self._desktop_sessions[key]

    def complete_login(self, code, flow):
        tokens = self.exchange_tokens(code, flow)
        identity = self.identity_from_token(tokens["id_token"], flow["nonce"])
        expiry = self.clock() + self.settings.session_seconds
        proxy = self.proxy_factory(tokens["id_token"], expires_at=expiry, clock=self.clock)
        try:
            proxy.ensure_allowed(force=True)
        except Exception:
            proxy.close()
            raise
        cookie = secrets.token_urlsafe(48)
        with self._lock:
            self._prune()
            self._desktop_sessions[cookie] = (identity, proxy, expiry, self._drive_grant(tokens))
        return cookie

    def _drive_grant(self, tokens, refresh=""):
        # Google lists the scopes the person actually granted; Drive may have been unticked.
        granted = DRIVE_SCOPE in str(tokens.get("scope", DRIVE_SCOPE)).split()
        return {"token": tokens.get("access_token", "") if granted else "",
                "expires_at": self.clock() + float(tokens.get("expires_in", 0) or 0),
                "refresh": tokens.get("refresh_token") or refresh}

    def drive_token(self, cookie):
        """The signed-in person's Google token for reading the update files, or "" without one."""
        entry = self._session(cookie)
        if not entry:
            return ""
        drive = entry[3]
        if drive["token"] and self.clock() < drive["expires_at"] - 60:
            return drive["token"]
        if drive["refresh"]:
            try:
                drive.update(self._drive_grant(self.refresh_access_token(drive["refresh"]), refresh=drive["refresh"]))
            except Exception:
                return ""
            return drive["token"]
        return ""

    def _session(self, cookie):
        with self._lock:
            self._prune()
            return self._desktop_sessions.get(cookie or "")

    def current_user(self, cookie):
        entry = self._session(cookie)
        if not entry:
            return None
        identity, proxy, _, _ = entry
        try:
            proxy.ensure_allowed()
        except PermissionError:
            self.logout(cookie)
            return None
        return identity

    def job_session(self, cookie):
        entry = self._session(cookie)
        if not entry:
            raise PermissionError("Sign in again before starting a lecture.")
        return entry[1].job()

    def logout(self, cookie):
        with self._lock:
            entry = self._desktop_sessions.pop(cookie or "", None)
        if entry:
            entry[1].close()


def make_desktop_server(settings, *, service=None):
    auth = service or DesktopAuthService(settings)
    server = make_private_server(settings, service=auth)

    @server.post("/auth/open-browser")
    async def open_browser(request: Request):
        if request.headers.get("origin") != settings.base_url:
            raise HTTPException(403, "Invalid request origin")
        opened = await run_in_threadpool(webbrowser.open, settings.base_url + "/auth/login")
        text = ("Your default browser has opened. Complete Google sign-in there; Lecture Trimmer will open after access is approved."
                if opened else "Open the address below in Chrome or Edge to sign in.")
        from lecture_trimmer.ui.ui_style import login_page
        return HTMLResponse(login_page(f'<h2>Continue in your browser</h2><p>{text}</p>'
                                      f'<a class="button" href="{settings.base_url}/auth/login">Continue to sign in</a>'),
                            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"})

    return server
