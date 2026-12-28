"""Small HTTP client for the Homebridge UI (homebridge-config-ui-x) REST API.

Standard library only, so the plugin needs no extra Python packages.

API used (homebridge-config-ui-x 5.x):
  POST /api/auth/login              {"username", "password"} -> {"access_token", "expires_in"}
  POST /api/auth/noauth             same answer, only when the UI runs with auth "none"
  GET  /api/accessories             list of HAP services
  GET  /api/accessories/layout      room layout of the logged-in UI user
  GET  /api/accessories/{uniqueId}  one service, characteristics refreshed
  PUT  /api/accessories/{uniqueId}  {"characteristicType", "value"} -> updated service

Accessory control needs Homebridge running in insecure mode (the default for hb-service).

``connect(settings)`` is the way in: it turns the plugin settings into a ready client (TLS,
login token reused across calls) and is the only place a client is created.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Iterator, Optional

from .settings import CONFIG_PATH, ENV_HINT, Settings, set_hint

# A clock that also counts system suspend, which time.monotonic leaves out on Linux and macOS.
# The same choice as deadline_clock in Hermes' hermes_time.py, which the SDK does not offer.
_CLOCK_ID = time.CLOCK_MONOTONIC if sys.platform == "darwin" else getattr(time, "CLOCK_BOOTTIME", None)


def clock() -> float:
    return time.monotonic() if _CLOCK_ID is None else time.clock_gettime(_CLOCK_ID)


DEFAULT_TIMEOUT = 25.0
# Renew the token this many seconds before the server says it expires.
_TOKEN_MARGIN = 120.0
# The most the plugin reads of any answer, success or error. The accessory list is the largest:
# about 2 KB of JSON per service, so 8 MiB holds thousands of services.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

MAY_HAVE_CHANGED = (
    "The accessory may have changed all the same. Read the accessory before sending it again."
)
# How the UI's 400 starts when a write to a bridge fails without a clear answer. hap-client 5.6.0
# gives up after 15 seconds (REQUEST_TIMEOUT_MS), although the bridge may have taken the write.
# A refused Homebridge pin has a full stop where this has a colon (requestFailure() in hap-client
# src/index.ts, setCharacteristic() in 5.3.0). setAccessoryCharacteristic() in the UI's
# accessories.service.ts passes the text on.
_BRIDGE_UNCLEAR = "Failed to control accessory:"
# That refusal, with the bridge's address. The text goes on with the pin the UI tried.
_REFUSED_PIN = re.compile(r"Homebridge pin for (\S+) is set to")
_LIKE_A_PIN = re.compile(r"[0-9]{3}-[0-9]{2}-[0-9]{3}")


class HomebridgeError(Exception):
    """A request failed. ``status`` is the HTTP status, or 0 for a network error. ``unclear``
    means Homebridge may have carried it out all the same."""

    def __init__(self, message: str, status: int = 0, unclear: bool = False):
        super().__init__(message)
        self.status = status
        self.unclear = unclear


class UnconfirmedWrite(HomebridgeError):
    """A write may have reached Homebridge, but no clear answer came back."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib follows GET redirects to any host with the Authorization header still on, so
    every redirect becomes an HTTPError instead, before urllib parses the new address. The UI
    API itself never redirects."""

    def http_error_302(self, req, fp, code, msg, headers):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


class HomebridgeClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        timeout: float = DEFAULT_TIMEOUT,
        ssl_context: Optional[ssl.SSLContext] = None,
    ):
        self.base_url = normalize_url(base_url)
        self.username = username
        self.password = password
        self.timeout = timeout
        self.ssl_context = ssl_context
        self._opener = urllib.request.build_opener(
            _NoRedirect, urllib.request.HTTPSHandler(context=ssl_context)
        )
        self._token: Optional[str] = None
        self._token_deadline = 0.0
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- auth

    def _login(self) -> str:
        if not self.username and not self.password:
            data = self._login_noauth()
        elif not self.username or not self.password:
            raise HomebridgeError(
                f"Only one of HOMEBRIDGE_USERNAME and HOMEBRIDGE_PASSWORD is set {ENV_HINT} "
                "Set both, or neither if the Homebridge UI runs without authentication."
            )
        else:
            data = self._login_password()
        token = data.get("access_token")
        if not token:
            raise HomebridgeError("Login answered without an access token.")
        try:
            ttl = float(data.get("expires_in") or 28800)
        except (TypeError, ValueError):
            ttl = 28800.0
        self._token = token
        self._token_deadline = clock() + max(60.0, ttl - _TOKEN_MARGIN)
        return token

    def _login_noauth(self) -> Any:
        """UIs with authentication turned off hand out tokens without a password."""
        try:
            return self._raw("POST", "/api/auth/noauth", {}, token=None, expect=dict)
        except HomebridgeError as exc:
            if exc.status in (401, 403):
                raise HomebridgeError(
                    "This Homebridge UI requires a login. Set HOMEBRIDGE_USERNAME and "
                    f"HOMEBRIDGE_PASSWORD {ENV_HINT}",
                    status=exc.status,
                ) from None
            raise

    def _login_password(self) -> Any:
        try:
            return self._raw(
                "POST",
                "/api/auth/login",
                {"username": self.username, "password": self.password},
                token=None,
                expect=dict,
            )
        except HomebridgeError as exc:
            if exc.status == 412:
                raise HomebridgeError(
                    f"Homebridge user '{self.username}' has two-factor authentication on, and the "
                    "plugin cannot enter codes. Create a separate Homebridge UI user without 2FA "
                    "for Hermes.",
                    status=412,
                ) from None
            if exc.status in (400, 401, 403):
                raise HomebridgeError(
                    f"Homebridge login failed for user '{self.username}' (HTTP {exc.status}). Check "
                    "HOMEBRIDGE_USERNAME and HOMEBRIDGE_PASSWORD, and that the user has no 2FA.",
                    status=exc.status,
                ) from None
            raise

    def _get_token(self, force: bool = False) -> str:
        with self._lock:
            if force or not self._token or clock() >= self._token_deadline:
                return self._login()
            return self._token

    # ------------------------------------------------------------- requests

    def _raw(
        self,
        method: str,
        path: str,
        body: Any = None,
        token: Optional[str] = None,
        expect: Optional[type] = None,
    ) -> Any:
        """One request. ``expect`` (dict or list) is the JSON type a success must have."""
        url = self.base_url + path
        headers = {"Accept": "application/json"}
        data = None
        sent = False

        def sending(content: bytes) -> Iterator[bytes]:
            # http.client asks for the body only once it is connected, TLS included. urllib wraps
            # errors from before and after that point in the same URLError.
            nonlocal sent
            sent = True
            yield content

        if body is not None:
            content = json.dumps(body).encode("utf-8")
            data = sending(content)
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(content))
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                status = resp.status
                raw = _read(resp, status)
        except urllib.error.HTTPError as exc:
            message, unclear = _error_message(exc)
            raise HomebridgeError(message, status=exc.code, unclear=unclear) from None
        except (OSError, http.client.HTTPException) as exc:
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            # urllib raises these two only before it waits for the answer
            early = isinstance(exc, (urllib.error.URLError, http.client.InvalidURL))
            if sent or (body is None and not early):
                raise self._no_answer(reason) from None
            if not early:  # only a proxy asked to open a tunnel (CONNECT) answers before the body
                reason = "the proxy sent an answer that is not valid HTTP"
            hint = _tls_hint(reason)
            host = urllib.parse.urlsplit(self.base_url).hostname or ""
            text = str(reason).lower()
            if host.endswith(".local") and ("name resolution" in text or "not known" in text):
                hint = (
                    " This machine cannot resolve .local (mDNS) names. Use the Homebridge host's IP "
                    f"address: hermes config set {CONFIG_PATH}.url http://<ip>:8581"
                )
            raise HomebridgeError(
                f"Could not reach Homebridge at {self.base_url}: {reason}.{hint}"
            ) from None
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            raise HomebridgeError(
                f"Homebridge sent a non-JSON answer to {method} {path}.", status=status, unclear=True
            ) from None
        if expect is not None and not isinstance(payload, expect):
            want = "list" if expect is list else "object"
            raise HomebridgeError(
                f"Homebridge answered {method} {path} with {type(payload).__name__}, not the "
                f"expected {want}.",
                status=status,
                unclear=True,
            )
        return payload

    def _no_answer(self, reason: Any) -> HomebridgeError:
        if isinstance(reason, TimeoutError):
            what = f"did not answer within {self.timeout:g} seconds (the timeout_seconds setting)"
        elif isinstance(reason, (OSError, http.client.IncompleteRead)):
            what = "closed the connection before its answer was complete"
        else:
            what = "sent an answer that is not valid HTTP"
        return HomebridgeError(f"Homebridge at {self.base_url} {what}.", unclear=True)

    def request(self, method: str, path: str, body: Any = None, expect: Optional[type] = None) -> Any:
        """Authenticated request. A GET logs in again once if the token was rejected. Anything
        else raises UnconfirmedWrite when it was sent and the outcome is not clear."""
        token = self._get_token()
        try:
            return self._raw(method, path, body, token=token, expect=expect)
        except HomebridgeError as exc:
            if method != "GET" and exc.unclear:
                raise UnconfirmedWrite(f"{str(exc).rstrip('.')}. {MAY_HAVE_CHANGED}") from None
            if exc.status != 401:
                raise
            if method != "GET":
                # The UI's AuthGuard (accessories.controller.ts) answers 401 before the write
                # runs. A write is still never sent twice; the next call logs in fresh.
                with self._lock:
                    if self._token == token:
                        self._token = None
                raise HomebridgeError(
                    "Homebridge rejected the login token (HTTP 401), so the write was not sent. "
                    "The plugin does not resend writes on its own. Send it again. The next call "
                    "logs in fresh.",
                    status=401,
                ) from None
        token = self._get_token(force=True)
        return self._raw(method, path, body, token=token, expect=expect)

    # ------------------------------------------------------------------ API

    def list_services(self) -> list[dict]:
        return self.request("GET", "/api/accessories", expect=list)

    def get_layout(self) -> list[dict]:
        """Rooms as arranged on the UI's Accessories page, for the user we log in as.

        The UI keeps one layout per UI user. A user who never arranged rooms gets a single
        empty default room.
        """
        rooms = self.request("GET", "/api/accessories/layout", expect=list)
        if not all(isinstance(r.get("services") or [], list) for r in rooms if isinstance(r, dict)):
            raise HomebridgeError("Unexpected answer for the UI layout: the services of a room are not a list.")
        return rooms

    def get_service(self, unique_id: str) -> dict:
        path = "/api/accessories/" + urllib.parse.quote(unique_id, safe="")
        return self.request("GET", path, expect=dict)

    def set_characteristic(self, unique_id: str, characteristic: str, value: Any) -> dict:
        """The updated service, as setAccessoryCharacteristic returns it. Raises
        UnconfirmedWrite when the write may have been carried out but the answer is not that."""
        data = self.request(
            "PUT",
            "/api/accessories/" + urllib.parse.quote(unique_id, safe=""),
            {"characteristicType": characteristic, "value": value},
        )
        if (
            not isinstance(data, dict)
            or data.get("uniqueId") != unique_id
            or not isinstance(data.get("serviceCharacteristics"), list)
            or not any(
                isinstance(c, dict) and c.get("type") == characteristic
                for c in data["serviceCharacteristics"]
            )
        ):
            raise UnconfirmedWrite(
                "Homebridge took the write but did not answer with the updated accessory, so it "
                "did not confirm the result. Read the accessory before sending it again."
            )
        return data


def normalize_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if url and "://" not in url:
        url = "http://" + url
    for suffix in ("/login", "/api"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    return url


# ------------------------------------------------------------------ connect

_clients: dict[str, HomebridgeClient] = {}
_clients_lock = threading.Lock()


def _ssl_context(verify_ssl: bool, ca_file: str) -> Optional[ssl.SSLContext]:
    """None means the system defaults (verify against the system CAs)."""
    if not verify_ssl:  # only when the user turned off verify_ssl, e.g. for the UI's self-signed cert
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if ca_file:
        try:
            return ssl.create_default_context(cafile=ca_file)
        except (OSError, ssl.SSLError) as exc:
            raise HomebridgeError(f"Could not load the certificate in ca_file ({ca_file}): {exc}") from None
    return None


def connect(settings: Settings) -> HomebridgeClient:
    """A client for the current settings. Calls with the same settings share one client, so
    the login token is reused. Changed settings get a fresh client on the next call."""
    url, user, password = settings.url, settings.username, settings.password
    # The whole URL, not urlsplit's netloc: a "/" or "#" in a password ends the netloc early.
    # Never echo the URL, the part before the @ is a password.
    if "@" in url:
        raise HomebridgeError(
            "The Homebridge URL has a user name or password in it. Put the login in "
            f"HOMEBRIDGE_USERNAME and HOMEBRIDGE_PASSWORD {ENV_HINT} Then set the URL "
            f"without it: {set_hint('url')} http://<host>:8581"
        )
    verify, ca_file, timeout = settings.verify_ssl, settings.ca_file, settings.timeout
    key = hashlib.sha256(
        "\0".join((url, user, password, str(verify), ca_file, str(timeout))).encode()
    ).hexdigest()
    with _clients_lock:
        client = _clients.get(key)
        if client is None:
            client = HomebridgeClient(
                url, user, password, timeout=timeout, ssl_context=_ssl_context(verify, ca_file)
            )
            _clients[key] = client
        return client



def _tls_hint(reason: Any) -> str:
    """Point at the setting that fixes a certificate or protocol mix-up."""
    if isinstance(reason, ssl.SSLCertVerificationError):
        if "hostname" in str(reason).lower() or "ip address mismatch" in str(reason).lower():
            return (
                " The certificate does not name this host. The UI's self-signed certificate only "
                "covers the names under ssl.selfSignedHostnames (localhost and 127.0.0.1 by "
                f"default). Add the host there, or skip the check: hermes config set "
                f"{CONFIG_PATH}.verify_ssl false"
            )
        return (
            " The certificate is not trusted. For the UI's self-signed certificate, copy "
            "ssl-certs/certificate.pem from the Homebridge storage folder to this machine and run: "
            f"hermes config set {CONFIG_PATH}.ca_file /path/to/certificate.pem "
            f"(or skip the check with {CONFIG_PATH}.verify_ssl false)"
        )
    text = str(reason).lower()
    if isinstance(reason, ssl.SSLError) and any(m in text for m in _PLAIN_HTTP_ERRORS):
        return (
            " The server does not seem to speak HTTPS; it probably answers in plain HTTP. "
            "Use an http:// URL."
        )
    return ""


# What OpenSSL says when the answer to a TLS hello is plain HTTP. Older OpenSSL reports
# "wrong version number"; newer builds, such as the one on GitHub's Ubuntu runners, report
# "record layer failure" instead.
_PLAIN_HTTP_ERRORS = ("wrong version number", "record layer failure")


def _read(fp: Any, status: int) -> bytes:
    """The body, at most MAX_RESPONSE_BYTES of it."""
    raw = fp.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise HomebridgeError(
            f"Homebridge sent an answer larger than {MAX_RESPONSE_BYTES:,} bytes, so the plugin "
            "did not read it.",
            status=status,
            unclear=True,
        )
    if getattr(fp, "length", None):  # http.client returns a body that ends early as it is
        raise http.client.IncompleteRead(raw)
    return raw


def _error_message(exc: urllib.error.HTTPError) -> tuple[str, bool]:
    """What to say about an HTTP error, and whether the request may have been carried out."""
    if 300 <= exc.code < 400:
        return (
            f"Homebridge answered with a redirect (HTTP {exc.code}). The plugin does not follow "
            "redirects, so the login token never goes to another address. Set the Homebridge "
            f"UI's own address, with http or https: {set_hint('url')} <url>"
        ), False
    detail = ""
    unclear = exc.code >= 500
    try:
        payload = json.loads(_read(exc, exc.code).decode("utf-8"))
        msg = payload.get("message")
        detail = "; ".join(msg) if isinstance(msg, list) else str(msg or "")
        unclear = unclear or (exc.code == 400 and detail.startswith(_BRIDGE_UNCLEAR))
    except HomebridgeError as too_big:
        detail = str(too_big)
    except (OSError, http.client.HTTPException):  # cut off, so which 400 it was is not known
        unclear = unclear or exc.code == 400
    except Exception:
        pass
    refused_pin = _REFUSED_PIN.search(detail)
    if refused_pin:
        return (
            f"The bridge at {refused_pin[1]} refused the Homebridge pin. Check the pin "
            "in Homebridge's config, set as bridge.pin or as _bridge.pin for a child bridge."
        ), unclear
    detail = _LIKE_A_PIN.sub("***-**-***", detail)
    if exc.code == 400 and "running in insecure mode" in detail:  # loadAccessories() in the UI
        detail += (
            " Turn on \"Enable UI Accessory Control\" in the Homebridge UI, under Settings > "
            "Startup & Environment, and restart Homebridge."
        )
    if exc.code == 401:
        return "Homebridge rejected the login (check HOMEBRIDGE_USERNAME / HOMEBRIDGE_PASSWORD, and that the user has no 2FA).", False
    if exc.code == 403:
        return "Homebridge refused the request (403). The Homebridge user lacks access.", False
    if exc.code == 429 and detail:
        return f"Homebridge: {detail}", False
    return f"Homebridge answered HTTP {exc.code}" + (f": {detail}" if detail else "."), unclear
