"""The accessory filter: which accessories Hermes may see, and which it may only read.

Three lists of patterns from the settings, all empty by default:

- ``accessory_denylist``: accessories Hermes never sees.
- ``accessory_allowlist``: when not empty, Hermes sees only these.
- ``read_only_accessories``: accessories Hermes sees but never writes to.

An accessory is hidden when a deny pattern matches it, or when the allow list is not empty
and no allow pattern matches it. The deny list always wins. A visible accessory is read-only
when a read-only pattern matches it.

Patterns are case-insensitive shell-style globs on the whole string:

- ``room:<glob>`` matches the accessory's room from the UI layout.
- ``type:<glob>`` matches the type as the UI shows it (Lock Mechanism) or the HAP type
  (LockMechanism).
- anything else matches the accessory id exactly, or any of its names as a glob.

No I/O here: ``Home`` applies the filter, ``write()`` refuses read-only accessories.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from .accessory import Accessory

DENY = "accessory_denylist"
ALLOW = "accessory_allowlist"
READ_ONLY = "read_only_accessories"

_ID = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class Verdict:
    """Why the filter decided: the setting and the pattern (None when nothing on the allow
    list matched)."""

    setting: str
    pattern: Optional[str]


class _Pattern:
    def __init__(self, text: str):
        self.text = text
        kind, _, rest = text.partition(":")
        kind = kind.strip().lower()
        if kind in ("room", "type") and rest.strip():
            self.kind, self.glob = kind, rest.strip().lower()
        elif kind in ("room", "type"):
            self.kind, self.glob = "", ""  # empty glob after the prefix: ignored
        else:
            self.kind, self.glob = "name", text.strip().lower()

    @property
    def is_id(self) -> bool:
        return self.kind == "name" and bool(_ID.match(self.glob))

    @property
    def needs_layout(self) -> bool:
        """Can a room or a UI name (both from the layout) decide this pattern?"""
        return self.kind == "room" or (self.kind == "name" and self.glob != "*" and not self.is_id)

    def matches(self, acc: "Accessory") -> bool:
        if self.kind == "room":
            return bool(acc.room) and fnmatchcase(acc.room.lower(), self.glob)
        if self.kind == "type":
            return any(t and fnmatchcase(t.lower(), self.glob) for t in (acc.type, acc.hap_type))
        if self.kind == "name":
            if self.glob == "*":  # everything, even an accessory without a name
                return True
            if self.is_id:
                return acc.id.lower() == self.glob
            return any(fnmatchcase(n.lower(), self.glob) for n in acc.names() if n)
        return False


def _patterns(entries: list[str]) -> list[_Pattern]:
    return [p for p in (_Pattern(e) for e in entries) if p.kind]


class AccessoryFilter:
    def __init__(self, deny: list[str] = (), allow: list[str] = (), read_only: list[str] = ()):
        self._deny = _patterns(list(deny))
        self._allow = _patterns(list(allow))
        self._read_only = _patterns(list(read_only))

    @classmethod
    def from_settings(cls, settings) -> "AccessoryFilter":
        return cls(settings.list_setting(DENY), settings.list_setting(ALLOW), settings.list_setting(READ_ONLY))

    @property
    def _patterns(self) -> list[_Pattern]:
        return self._deny + self._allow + self._read_only

    @property
    def needs_rooms(self) -> bool:
        """A room: pattern is configured, so rooms must be known before filtering."""
        return any(p.kind == "room" for p in self._patterns)

    @property
    def needs_layout(self) -> bool:
        """Rooms or UI names (both from the layout) can decide a pattern."""
        return any(p.needs_layout for p in self._patterns)

    def hidden(self, acc: "Accessory") -> Optional[Verdict]:
        """Why the accessory is hidden, or None when it is visible."""
        for p in self._deny:
            if p.matches(acc):
                return Verdict(DENY, p.text)
        if self._allow and not any(p.matches(acc) for p in self._allow):
            return Verdict(ALLOW, None)
        return None

    def read_only(self, acc: "Accessory") -> Optional[Verdict]:
        """Why a visible accessory is read-only, or None when it may be written to."""
        for p in self._read_only:
            if p.matches(acc):
                return Verdict(READ_ONLY, p.text)
        return None
