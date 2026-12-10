"""Small HTTP client for the Homebridge UI (homebridge-config-ui-x) REST API.

Standard library only, so the plugin needs no extra Python packages.

API used (homebridge-config-ui-x 5.x):
  POST /api/auth/login              {"username", "password"} -> {"access_token", "expires_in"}
  GET  /api/accessories             list of HAP services
  GET  /api/accessories/layout      room layout of the logged-in UI user
  GET  /api/accessories/{uniqueId}  one service, characteristics refreshed
  PUT  /api/accessories/{uniqueId}  {"characteristicType", "value"} -> updated service

Accessory control needs Homebridge running in insecure mode (the default for hb-service).
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

try:  # advances through system suspend, unlike time.monotonic on some platforms
    from hermes_time import deadline_clock as _clock
except Exception:  # pragma: no cover - outside Hermes (tests)
    _clock = time.monotonic


DEFAULT_TIMEOUT = 25.0
# Renew the token this many seconds before the server says it expires.
_TOKEN_MARGIN = 120.0


class HomebridgeError(Exception):
    """A request failed. ``status`` is the HTTP status, or 0 for a network error."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class HomebridgeClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        timeout: float = DEFAULT_TIMEOUT,
        opener: Optional[Callable[..., Any]] = None,
    ):
        self.base_url = normalize_url(base_url)
        self.username = username
        self.password = password
        self.timeout = timeout
        self._open = opener or urllib.request.urlopen
        self._token: Optional[str] = None
        self._token_deadline = 0.0
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- auth

    def _login(self) -> str:
        if not self.username or not self.password:
            raise HomebridgeError(
                "Homebridge credentials are missing. Set HOMEBRIDGE_USERNAME and "
                "HOMEBRIDGE_PASSWORD in ~/.hermes/.env."
            )
        try:
            data = self._raw(
                "POST",
                "/api/auth/login",
                {"username": self.username, "password": self.password},
                token=None,
            )
        except HomebridgeError as exc:
            if exc.status in (400, 401, 403):
                raise HomebridgeError(
                    f"Homebridge login failed for user '{self.username}' (HTTP {exc.status}). Check "
                    "HOMEBRIDGE_USERNAME and HOMEBRIDGE_PASSWORD, and that the user has no 2FA.",
                    status=exc.status,
                ) from None
            raise
        token = (data or {}).get("access_token")
        if not token:
            raise HomebridgeError("Login answered without an access token.")
        try:
            ttl = float((data or {}).get("expires_in") or 28800)
        except (TypeError, ValueError):
            ttl = 28800.0
        self._token = token
        self._token_deadline = _clock() + max(60.0, ttl - _TOKEN_MARGIN)
        return token

    def _get_token(self, force: bool = False) -> str:
        with self._lock:
            if force or not self._token or _clock() >= self._token_deadline:
                return self._login()
            return self._token

    # ------------------------------------------------------------- requests

    def _raw(self, method: str, path: str, body: Any = None, token: Optional[str] = None) -> Any:
        url = self.base_url + path
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._open(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raise HomebridgeError(_error_message(exc), status=exc.code) from None
        except urllib.error.URLError as exc:
            hint = ""
            host = urllib.parse.urlsplit(self.base_url).hostname or ""
            reason = str(exc.reason).lower()
            if host.endswith(".local") and ("name resolution" in reason or "not known" in reason):
                hint = (
                    " This machine cannot resolve .local (mDNS) names. Use the Pi's IP: hermes config set "
                    "plugins.entries.hermes-homebridge.settings.url http://<ip>:8581"
                )
            raise HomebridgeError(
                f"Could not reach Homebridge at {self.base_url}: {exc.reason}.{hint}"
            ) from None
        except (TimeoutError, OSError) as exc:
            raise HomebridgeError(f"Could not reach Homebridge at {self.base_url}: {exc}") from None
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            raise HomebridgeError(f"Homebridge sent a non-JSON answer to {method} {path}.") from None

    def request(self, method: str, path: str, body: Any = None) -> Any:
        """Authenticated request. Logs in again once if the token was rejected."""
        token = self._get_token()
        try:
            return self._raw(method, path, body, token=token)
        except HomebridgeError as exc:
            if exc.status != 401:
                raise
        token = self._get_token(force=True)
        return self._raw(method, path, body, token=token)

    # ------------------------------------------------------------------ API

    def list_services(self) -> list[dict]:
        data = self.request("GET", "/api/accessories")
        return data if isinstance(data, list) else []

    def get_layout(self) -> list[dict]:
        """Rooms as arranged on the UI's Accessories page, for the user we log in as.

        The UI keeps one layout per UI user. A user who never arranged rooms gets a single
        empty default room.
        """
        data = self.request("GET", "/api/accessories/layout")
        return data if isinstance(data, list) else []

    def get_service(self, unique_id: str) -> dict:
        return self.request("GET", "/api/accessories/" + urllib.parse.quote(unique_id, safe=""))

    def set_characteristic(self, unique_id: str, characteristic: str, value: Any) -> dict:
        return self.request(
            "PUT",
            "/api/accessories/" + urllib.parse.quote(unique_id, safe=""),
            {"characteristicType": characteristic, "value": value},
        )


def normalize_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if url and "://" not in url:
        url = "http://" + url
    for suffix in ("/login", "/api"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    return url


def _error_message(exc: urllib.error.HTTPError) -> str:
    detail = ""
    try:
        payload = json.loads(exc.read().decode("utf-8"))
        msg = payload.get("message")
        detail = "; ".join(msg) if isinstance(msg, list) else str(msg or "")
    except Exception:
        pass
    if exc.code == 401:
        return "Homebridge rejected the login (check HOMEBRIDGE_USERNAME / HOMEBRIDGE_PASSWORD, and that the user has no 2FA)."
    if exc.code == 403:
        return "Homebridge refused the request (403). The Homebridge user lacks access."
    return f"Homebridge answered HTTP {exc.code}" + (f": {detail}" if detail else ".")
