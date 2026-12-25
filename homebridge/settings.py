"""The plugin's settings and secrets, read at call time so edits apply without a restart."""

from __future__ import annotations

import math
import os
from typing import Any

from hermes_sdk import Services

DEFAULT_URL = "http://homebridge.local:8581"
URL_ENV = "HOMEBRIDGE_URL"
USER_ENV = "HOMEBRIDGE_USERNAME"
PASSWORD_ENV = "HOMEBRIDGE_PASSWORD"

# Where the settings live in Hermes' config, for `hermes config set` hints.
CONFIG_PATH = "plugins.entries.hermes-homebridge.settings"


def set_hint(key: str) -> str:
    """The command a user runs to change one setting, for error messages."""
    return f"hermes config set {CONFIG_PATH}.{key}"


def list_hint(key: str) -> str:
    """The same for a list setting. Without the brackets Hermes stores text, and warns about it."""
    return f"{set_hint(key)} \"['<pattern>', '<pattern>']\""


# Where the login goes, for error messages. Names no path: it differs per profile and Hermes home.
ENV_HINT = (
    "in the .env file of the Hermes profile in use. `hermes config env-path` prints its path "
    "(`hermes -p <profile> config env-path` for a named profile)."
)


# The string forms a true/false setting accepts. ``hermes config set`` already turns true/yes/on
# and false/no/off into booleans (hermes_cli/config_set_scalars.py), but YAML can keep quoted
# ones as text, and "1"/"0" have been accepted as text before.
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class SettingsError(Exception):
    """A setting could not be read, or holds something the plugin cannot use. The call stops:
    a guessed default could turn off a safety setting."""


class Settings:
    """Reads the plugin's settings and secrets at call time, so edits apply without a restart."""

    def __init__(self, services: Services):
        self._services = services

    def _secret(self, name: str) -> str:
        """A secret of the active profile, or empty when it is not set. No os.environ fallback:
        under a multiplexing gateway it could hand over another profile's credentials. Failures
        propagate and stop the call, also for a name that plugin.yaml does not declare."""
        return self._services.secrets.get(name) or ""

    def _config(self, key: str, default: Any) -> Any:
        """The setting, or ``default`` when it is not set. Hermes only warns at load time when
        a value has the wrong type (hermes_cli/plugins_manifest.py, validate_config_schema),
        so each property checks its own."""
        try:
            value = self._services.settings.get(key)
        except Exception as exc:
            raise SettingsError(
                f"Could not read the setting {CONFIG_PATH}.{key} ({exc}). Nothing is done until "
                f"it can be read. Check the plugin settings in config.yaml."
            ) from None
        return default if value is None else value

    def _flag(self, key: str, default: bool) -> bool:
        """A true/false setting. Anything else stops the call instead of guessing."""
        value = self._config(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            text = value.strip().lower()
            if not text:
                return default  # cleared, the same as not set
            if text in _TRUE:
                return True
            if text in _FALSE:
                return False
        raise SettingsError(
            f"{CONFIG_PATH}.{key} is {value!r}, which is not true or false (yes/no and on/off "
            f"also work). Nothing is done until it is fixed: {set_hint(key)} true (or false)"
        )

    @property
    def configured_url(self) -> str:
        """The URL the user set, or empty when falling back to the default."""
        return str(self._config("url", "") or "").strip() or self._secret(URL_ENV).strip()

    @property
    def url(self) -> str:
        return self.configured_url or DEFAULT_URL

    @property
    def username(self) -> str:
        return self._secret(USER_ENV).strip()

    @property
    def password(self) -> str:
        return self._secret(PASSWORD_ENV)

    @property
    def allow_unsecure(self) -> bool:
        return self._flag("allow_unsecure_actions", False)

    @property
    def verify_ssl(self) -> bool:
        return self._flag("verify_ssl", True)

    @property
    def ca_file(self) -> str:
        value = str(self._config("ca_file", "") or "").strip()
        return os.path.expanduser(value) if value else ""

    def list_setting(self, key: str) -> list[str]:
        """A list setting, such as the accessory filter's. ``hermes config set`` stores a value
        without brackets as a string, so a string is split on commas. Entries are
        trimmed. Not set, an empty list or an empty string is an empty list. Anything else
        that gives no usable pattern stops the call: an allow list that silently became empty
        would let everything through."""
        value = self._config(key, [])
        if isinstance(value, str):
            value = value.split(",") if value.strip() else []
        if not isinstance(value, list):
            raise SettingsError(
                f"{CONFIG_PATH}.{key} is a {type(value).__name__}, not a list of patterns. Nothing "
                f"is done until it is fixed: {list_hint(key)}"
            )
        entries = [v.strip() if isinstance(v, str) else "" for v in value]
        if not all(entries):
            raise SettingsError(
                f"{CONFIG_PATH}.{key} has an empty entry, or one that is not text, in {value!r}. "
                f"Nothing is done until it is fixed. Remove the empty entry (a doubled or "
                f"trailing comma) or quote the pattern."
            )
        return entries

    @property
    def timeout(self) -> float:
        """Seconds, kept between 3 and 100. A batch starts no new write after 300 seconds
        (batch.py) and Hermes ends a tool call after 420, so the last write has to fit between."""
        value = self._config("timeout_seconds", 25)
        if isinstance(value, str) and not value.strip():
            value = 25  # cleared, the same as not set
        try:
            seconds = math.nan if isinstance(value, bool) else float(value)
        except (TypeError, ValueError, OverflowError):
            seconds = math.nan
        if not math.isfinite(seconds):
            raise SettingsError(
                f"{CONFIG_PATH}.timeout_seconds is {value!r}, which is not a number of seconds. "
                f"Nothing is done until it is fixed: {set_hint('timeout_seconds')} 25"
            )
        return min(100.0, max(3.0, seconds))


def is_configured(settings: Settings) -> bool:
    """Credentials, or at least a URL: a UI without authentication needs no credentials."""
    return bool(settings.username and settings.password) or bool(settings.configured_url)
