"""Reference client for an AI gateway used in desktop mode.

Desktop mode never stores provider API keys on the user's computer. Instead the
signed-in user's Google ID token is exchanged for a short-lived gateway session,
and every AI request goes through the gateway, which checks an allowlist, calls
the model provider and reports usage/cost.

The app loads this file per login (see lecture_trimmer/integrations/gateway.py),
so each account gets its own token cache. Replace it with your own gateway
client if your gateway speaks a different protocol; the app only needs the
names defined here.

Expected gateway endpoints (all JSON over HTTPS):
    POST /api/session         Google ID token -> {"session_token", "expires_at_ms"}
    POST /api/allowlist       {"app"} -> {"allowed": bool}
    POST /api/gemini/generate generateContent body -> Gemini-shaped reply (+ usage)
    POST /api/gemini/native   same, request and reply passed through unchanged
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from typing import Any, Dict

import requests

APP_NAME = os.environ.get("TRIMMER_GATEWAY_APP", "Lecture_Trimmer")
PROXY_BASE_URL = os.environ.get("TRIMMER_GATEWAY_URL", "https://gateway.example.com").rstrip("/")

_TIMEOUT = 30
_AI_TIMEOUT = 300
_MAX_SESSIONS = 100

_sessions: Dict[str, Dict[str, Any]] = {}
_sessions_lock = threading.Lock()


def new_task_id(prefix: str = "task") -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _google_token(google_token) -> str:
    return google_token() if callable(google_token) else google_token


def _session_token(google_token, force_new: bool = False) -> str:
    """Cached gateway session for this Google login, minted on first use."""
    google = _google_token(google_token)
    if not force_new:
        with _sessions_lock:
            hit = _sessions.get(google)
            if hit and time.time() < hit["expiry"] - 60:
                return hit["token"]
    try:
        r = requests.post(f"{PROXY_BASE_URL}/api/session", json={},
                          headers={"Authorization": f"Bearer {google}"}, timeout=_TIMEOUT)
        if r.status_code == 200:
            data = r.json()
            token = data.get("session_token") or ""
            if token:
                with _sessions_lock:
                    if len(_sessions) >= _MAX_SESSIONS:
                        _sessions.clear()
                    _sessions[google] = {"token": token,
                                         "expiry": float(data.get("expires_at_ms") or 0) / 1000}
                return token
    except requests.RequestException:
        pass
    return google


def _post(path: str, google_token, payload: Dict[str, Any], timeout: int):
    """POST to the gateway; on 401 mint a fresh session once."""
    def send(force_new):
        return requests.post(f"{PROXY_BASE_URL}{path}", json=payload, timeout=timeout,
                             headers={"Authorization": f"Bearer {_session_token(google_token, force_new)}"})
    r = send(False)
    return send(True) if r.status_code == 401 else r


def _raise_proxy_error(name: str, r) -> None:
    # The app replaces this with a version that never keeps response bodies.
    if r.status_code != 200:
        raise RuntimeError(f"{name} failed {r.status_code}")


def check_allowed_status(google_token, app: str = APP_NAME) -> str:
    """One of: allowed, denied, error. Fails closed."""
    if not google_token:
        return "denied"
    try:
        r = _post("/api/allowlist", google_token, {"app": app}, _TIMEOUT)
        if r.status_code == 200:
            return "allowed" if r.json().get("allowed") else "denied"
        return "denied" if r.status_code == 403 else "error"
    except Exception:
        return "error"


def _generate(path: str, name: str, google_token, *, model: str, request: dict, app: str = APP_NAME,
              task_id: str = "", filename: str = "", input_unit: str = "", count: Any = None,
              **_ignored) -> dict:
    payload = {"app": app, "model": model, "request": request, "task_id": task_id,
               "filename": filename, "input_unit": input_unit, "count": count}
    r = _post(path, google_token, payload, _AI_TIMEOUT)
    _raise_proxy_error(name, r)
    return r.json()


def gemini_generate(google_token, **kwargs) -> dict:
    """Ordinary Gemini text/image request through the gateway."""
    return _generate("/api/gemini/generate", "gemini", google_token, **kwargs)


def gemini_native(google_token, **kwargs) -> dict:
    """Native generateContent body and reply, unchanged (needed for word timings)."""
    return _generate("/api/gemini/native", "gemini native", google_token, **kwargs)
