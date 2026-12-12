"""The plugin's settings and secrets, read at call time so edits apply without a restart."""

from __future__ import annotations

import json
import os
from typing import Any, Optional

DEFAULT_URL = "http://homebridge.local:8581"
URL_ENV = "HOMEBRIDGE_URL"
USER_ENV = "HOMEBRIDGE_USERNAME"
PASSWORD_ENV = "HOMEBRIDGE_PASSWORD"

# Where the settings live in Hermes' config, for `hermes config set` hints.
CONFIG_PATH = "plugins.entries.hermes-homebridge.settings"


def _get_secret(name: str) -> Optional[str]:
    try:
        from agent.secret_scope import get_secret
    except Exception:  # outside Hermes (tests)
        return os.environ.get(name)
    return get_secret(name)


class Settings:
    """Reads the plugin's settings and secrets at call time, so edits apply without a restart."""

    def __init__(self, ctx: Any = None):
        self._ctx = ctx

    def _config(self, key: str, default: Any) -> Any:
        if self._ctx is None:
            return default
        try:
            value = self._ctx.get_config(key, default=default)
        except Exception:
            return default
        return default if value is None else value

    @property
    def configured_url(self) -> str:
        """The URL the user set, or empty when falling back to the default."""
        return str(self._config("url", "") or "").strip() or (_get_secret(URL_ENV) or "").strip()

    @property
    def url(self) -> str:
        return self.configured_url or DEFAULT_URL

    @property
    def username(self) -> str:
        return (_get_secret(USER_ENV) or "").strip()

    @property
    def password(self) -> str:
        return _get_secret(PASSWORD_ENV) or ""

    @property
    def allow_unsecure(self) -> bool:
        value = self._config("allow_unsecure_actions", False)
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)

    @property
    def verify_ssl(self) -> bool:
        value = self._config("verify_ssl", True)
        if isinstance(value, str):
            return value.strip().lower() not in {"0", "false", "no", "off"}
        return bool(value)

    @property
    def ca_file(self) -> str:
        value = str(self._config("ca_file", "") or "").strip()
        return os.path.expanduser(value) if value else ""

    def _list(self, key: str) -> list[str]:
        """A list setting. ``hermes config set`` stores a string, so a string is split on
        commas; a YAML list stays as it is. Entries are trimmed, empty ones dropped."""
        value = self._config(key, [])
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("["):  # a JSON list typed as a string
                try:
                    parsed = json.loads(text)
                except ValueError:
                    parsed = None
                if isinstance(parsed, list):
                    value = parsed
            if isinstance(value, str):
                value = text.split(",")
        if not isinstance(value, (list, tuple)):
            return []
        return [str(v).strip() for v in value if v is not None and str(v).strip()]

    @property
    def accessory_denylist(self) -> list[str]:
        return self._list("accessory_denylist")

    @property
    def accessory_allowlist(self) -> list[str]:
        return self._list("accessory_allowlist")

    @property
    def read_only_accessories(self) -> list[str]:
        return self._list("read_only_accessories")

    @property
    def timeout(self) -> float:
        try:
            return max(3.0, float(self._config("timeout_seconds", 25)))
        except (TypeError, ValueError):
            return 25.0


def is_configured(settings: Optional[Settings] = None) -> bool:
    """Credentials, or at least a URL: a UI without authentication needs no credentials."""
    settings = settings or Settings()
    try:
        return bool(settings.username and settings.password) or bool(settings.configured_url)
    except Exception:
        return False
