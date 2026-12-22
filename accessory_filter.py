"""The accessory filter: which accessories Hermes may see, and which it may only read.

Three lists of patterns from the settings, all empty by default:

- ``accessory_denylist``: accessories left out of every listing and refused by every tool.
- ``accessory_allowlist``: when not empty, Hermes sees only these.
- ``read_only_accessories``: accessories Hermes sees but never writes to.

An accessory is hidden when a deny pattern matches it, or when the allow list is not empty
and no allow pattern matches it. The deny list always wins. A visible accessory is read-only
when a read-only pattern matches it.

Patterns match the whole string and ignore case. ``*`` and ``?`` are the only special
characters, so ``[`` matches itself:

- ``room:<glob>`` matches the accessory's room from the UI layout.
- ``type:<glob>`` matches the type as the UI shows it (Lock Mechanism) or the HAP type
  (LockMechanism).
- anything else matches the accessory id exactly, or any of its names as a glob.

``check()`` stops the call when a deny or read-only ``room:`` entry fits no room, or when an
entry has an unknown prefix and is no name either.

No I/O here: ``Home`` applies the filter, ``write()`` refuses read-only accessories.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Optional

from .settings import CONFIG_PATH, SettingsError, set_hint

if TYPE_CHECKING:
    from .accessory import Accessory

DENY = "accessory_denylist"
ALLOW = "accessory_allowlist"
READ_ONLY = "read_only_accessories"

NO_ROOMS = (
    "No rooms are set up for the Homebridge user Hermes logs in as. Rooms come from the "
    "Homebridge UI Accessories page and are kept per UI user: log in to the UI as that user "
    "and drag the accessories into rooms."
)

_ID = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class Verdict:
    """Why the filter decided: the setting and the pattern (None when nothing on the allow
    list matched)."""

    setting: str
    pattern: Optional[str]


class _Pattern:
    def __init__(self, text: str, setting: str):
        self.text = text
        self.setting = setting
        kind, _, rest = text.partition(":")
        kind = kind.strip().lower()
        if kind in ("room", "type") and not rest.strip():
            raise SettingsError(
                f"'{text}' in {CONFIG_PATH}.{setting} has nothing after '{kind}:'. Nothing is done "
                f"until it is fixed. Give a glob such as room:Study or type:Lock*, or remove it."
            )
        self.kind, glob = (kind, rest) if kind in ("room", "type") else ("name", text)
        self.glob = glob.strip().lower().replace("[", "[[]")  # fnmatch reads [old] as a set
        # One word before a colon looks like a prefix, so it may be a misspelled one.
        self.unknown_prefix = self.kind == "name" and ":" in text and len(kind.split()) < 2

    @property
    def is_id(self) -> bool:
        return self.kind == "name" and bool(_ID.match(self.glob))

    @property
    def needs_layout(self) -> bool:
        """Can a room or a UI name (both from the layout) decide this pattern?"""
        return self.kind == "room" or (self.kind == "name" and self.glob != "*" and not self.is_id)

    def fits_room(self, room: str) -> bool:
        return bool(room) and fnmatchcase(room.lower(), self.glob)

    def matches(self, acc: "Accessory") -> bool:
        if self.kind == "room":
            return self.fits_room(acc.room)
        if self.kind == "type":
            return any(t and fnmatchcase(t.lower(), self.glob) for t in (acc.type, acc.hap_type))
        if self.glob == "*":  # everything, even an accessory without a name
            return True
        if self.is_id:
            # An old id that several accessories share hides or protects all of them, and allows none.
            return acc.has_id(self.glob) or (self.setting != ALLOW and acc.old_id == self.glob)
        return any(fnmatchcase(n.lower(), self.glob) for n in acc.names() if n)


class AccessoryFilter:
    def __init__(self, deny: list[str] = (), allow: list[str] = (), read_only: list[str] = ()):
        self._deny = [_Pattern(e, DENY) for e in deny]
        self._allow = [_Pattern(e, ALLOW) for e in allow]
        self._read_only = [_Pattern(e, READ_ONLY) for e in read_only]

    @classmethod
    def from_settings(cls, settings) -> "AccessoryFilter":
        return cls(settings.list_setting(DENY), settings.list_setting(ALLOW), settings.list_setting(READ_ONLY))

    @property
    def _patterns(self) -> list[_Pattern]:
        return self._deny + self._allow + self._read_only

    @property
    def needs_rooms(self) -> bool:
        """A room: pattern is configured, so a home without rooms explains an empty list."""
        return any(p.kind == "room" for p in self._patterns)

    @property
    def needs_layout(self) -> bool:
        """Rooms or UI names (both from the layout) can decide a pattern. Then the layout is
        required: a name pattern cannot tell a UI name from the others, so without the layout
        it could miss the accessory it was meant for."""
        return any(p.needs_layout for p in self._patterns)

    def check(self, accessories: list["Accessory"], rooms: list[str]) -> None:
        """Raise SettingsError for an entry that protects nothing although it looks right: a room
        that does not exist, or a prefix other than room: and type: that is not part of a name
        either. An allow entry for an unknown room is left alone, since it lets nothing through."""
        for p in self._patterns:
            if p.kind == "room" and p.setting != ALLOW and not any(map(p.fits_room, rooms)):
                why = "matches no room, so it protects nothing. "
                why += f"The rooms are: {', '.join(rooms)}." if rooms else NO_ROOMS
            elif p.unknown_prefix and accessories and not any(map(p.matches, accessories)):
                why = (
                    "matches no accessory name, and the only prefixes are room: and type:. Use one "
                    "of those, as in room:Study or type:Lock*. If the colon is part of a name, "
                    f"write ? for it, as in '{p.text.replace(':', '?')}'."
                )
            else:
                continue
            raise SettingsError(
                f"'{p.text}' in {CONFIG_PATH}.{p.setting} {why} Nothing is shown or changed until "
                f"this is fixed. To set the whole list again: {set_hint(p.setting)} "
                f"\"<pattern>, <pattern>\""
            )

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
