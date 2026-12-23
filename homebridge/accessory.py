"""One accessory as the plugin sees it: a service from the Homebridge UI API plus what the UI
layout adds (room, UI name).

Everything that knows the shape of a service from ``GET /api/accessories`` lives here: where
a value is read from, which characteristics are plumbing, how bools are reported, which names
the accessory goes by, and the list and detail forms the tools return.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Optional

# Values that only describe the service, not its state.
_SKIP_VALUES = {"Name", "ConfiguredName", "Identify"}

# Services the UI's Accessories page hides too (hiddenTypes in its accessories.service.ts),
# minus InputSource. TV inputs stay findable by id and name. Home.select() folds them out of
# listings while their Television is listed, and the Television lists them (tv_parts).
_HIDDEN_SERVICE_TYPES = {
    "ProtocolInformation", "LockManagement", "CameraRTPStreamManagement",
    "NFCAccess", "BridgedNode", "History",
}

# Serial numbers that do not say which device it is: HAP's default, or none at all (deviceSerial()
# in homebridge-config-ui-x 5.31, ui/src/app/core/accessories/accessories.service.ts).
_NO_SERIAL = (None, "", "Default-SerialNumber")

# HAP plumbing with no meaning to a person: binary TLV blobs (transition setup, camera and
# NFC config) and the transition counter that goes with them. Hidden everywhere.
_INTERNAL_FORMATS = {"tlv8", "data"}
_INTERNAL_TYPES = {"CharacteristicValueActiveTransitionCount"}

# Left out of listings only, still shown in the detail. homebridge-hue adds the first two:
# Resource is the bridge's own path (/lights/1), BrightnessChange a relative dimmer that always
# reads 0. StatusFault and StatusActive become the "fault" flag instead.
_LIST_SKIP = {"Resource", "BrightnessChange", "StatusFault", "StatusActive"}

_STATUS_FAULT_NOTE = (
    "The device reports a fault (StatusFault 1). For many plugins, Hue among them, that means "
    "it is unreachable, for example powered off at the wall. Its other values "
    "may be stale."
)
_STATUS_ACTIVE_NOTE = (
    "The sensor reports it is not working (StatusActive false). Its other values may be stale."
)
# Not "the last known values": when a read fails while HAP-NodeJS builds the accessory list, it fills
# in a default (Characteristic.toHAP() and getDefaultValue(), 2.2.2 and 2.4.0), and that value stays.
NOT_RESPONDING_NOTE = (
    "The characteristics in not_responding did not answer Homebridge (\"No Response\" in Apple "
    "Home). Any value shown for them is not current: it is an old value or a HomeKit default such "
    "as 0 or false."
)


def _internal(typ: Any, fmt: Any) -> bool:
    return typ in _SKIP_VALUES or typ in _INTERNAL_TYPES or fmt in _INTERNAL_FORMATS


def normalize(fmt: Any, value: Any) -> Any:
    """HAP sends bool characteristics as 1/0. Report them as true/false, like the input."""
    if fmt == "bool" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    return value


def _int_or_none(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _word_in(part: str, hay: str) -> bool:
    # "lights" should find a Lightbulb, "lamps" a lamp
    return part in hay or (len(part) > 3 and part.endswith("s") and part[:-1] in hay)


class Accessory:
    """A service from the UI API. ``room`` and ``ui_name`` are set from the UI layout, if read.

    Names: Homebridge names a service after its HAP Name characteristic, set by the device
    plugin. Renaming in Apple Home mostly stays inside HomeKit. Two other names do reach
    Homebridge: ConfiguredName, which Apple Home writes back where the service has it (TVs and
    their inputs always do, some plugins add it to other services), and customName from the
    Homebridge UI's Accessories page (``ui_name``). Apple Home rooms never reach Homebridge.
    """

    def __init__(self, raw: dict, room: str = "", ui_name: str = "",
                 read_only_pattern: Optional[str] = None, old_id_shared: bool = False):
        self.raw = raw
        self.room = room
        self.ui_name = ui_name
        # The read_only_accessories pattern that matched, set by Home from the accessory
        # filter. write() refuses every write while it is set.
        self.read_only_pattern = read_only_pattern
        # Several services had this ``old_id``, so it does not say which one is meant.
        self.old_id_shared = old_id_shared

    @property
    def read_only(self) -> bool:
        return self.read_only_pattern is not None

    @staticmethod
    def visible(services: Any) -> list["Accessory"]:
        """The services worth showing, as the UI's Accessories page shows them."""
        found = [Accessory(s) for s in services or [] if isinstance(s, dict)]
        old_ids = Counter(a.old_id for a in found)  # over every service, as the UI counts them
        for acc in found:
            acc.old_id_shared = old_ids[acc.old_id] > 1
        return [
            a for a in found
            if not a.raw.get("hidden") and a.id and a.hap_type not in _HIDDEN_SERVICE_TYPES
        ]

    def refreshed(self, raw: Any) -> "Accessory":
        """The same accessory with newer data from the API, keeping room, UI name, the read-only
        verdict and the type, which the guard in write.py goes by."""
        if not isinstance(raw, dict):
            return self
        raw = {**raw, "type": self.raw.get("type")}
        return Accessory(raw, self.room, self.ui_name, self.read_only_pattern, self.old_id_shared)

    # ---------------------------------------------------------------- identity

    @property
    def id(self) -> str:
        return str(self.raw.get("uniqueId") or "")

    @property
    def old_id(self) -> str:
        """The id this service had before UI 5.30.2, "" when the UI does not send it. hap-client
        5.4.0 and older built ids without separators, so two services could share one."""
        return str(self.raw.get("legacyUniqueId") or "")

    def has_id(self, uid: Any) -> bool:
        """Its id, or its old id when no other service had the same one: the rule of the UI's
        findService() (homebridge-config-ui-x 5.31, src/modules/accessories/accessories.service.ts)."""
        return bool(uid) and (uid == self.id or (uid == self.old_id and not self.old_id_shared))

    @property
    def name(self) -> str:
        """Without spaces around it: Homebridge passes them on, and no filter pattern has them."""
        return str(self.raw.get("serviceName") or "").strip()

    @property
    def hap_type(self) -> str:
        """The HAP service type, for example Lightbulb or InputSource."""
        return str(self.raw.get("type") or "")

    @property
    def type(self) -> str:
        """The type as the UI shows it, for example Lightbulb or Input Source."""
        return str(self.raw.get("humanType") or self.raw.get("type") or "")

    @property
    def bridge(self) -> str:
        inst = self.raw.get("instance") or {}
        return str(inst.get("displayName") or inst.get("name") or "")

    def same_device(self, other: "Accessory") -> bool:
        """Services on the same HAP accessory of the same bridge, like a TV and its inputs."""
        bridge = lambda a: (a.raw.get("instance") or {}).get("username")  # noqa: E731
        return self.raw.get("aid") == other.raw.get("aid") and bridge(self) == bridge(other)

    def is_input_of(self, tv: "Accessory") -> bool:
        """An Input Source on the same accessory and bridge as this Television. The UI goes
        through the Television's linked iids on that aid and bridge (sortIntoRooms() in
        accessories.service.ts). This does not read ``linked``, so any input on the same
        accessory counts."""
        return self.hap_type == "InputSource" and tv.hap_type == "Television" and self.same_device(tv)

    def is_layout_entry(self, entry: dict, name_ids: list) -> bool:
        """The UI's servicesMatch() (homebridge-config-ui-x 5.31,
        ui/src/app/core/accessories/accessories.service.ts). ``name_ids`` holds the
        nameBasedUniqueId of every layout entry. It hashes no serial number, so plugs of the same
        model share it.

        Accepting an old id is our own addition. The UI does not rewrite the ids in a saved layout
        when it is upgraded, only when a user changes the Accessories page."""
        raw = self.raw
        if entry.get("bridge") != (raw.get("instance") or {}).get("username"):
            return False
        if raw.get("protocol") == "matter" or self.id.startswith("matter:"):
            return entry.get("uniqueId") == self.id
        serial = (raw.get("accessoryInformation") or {}).get("Serial Number")
        serials_known = entry.get("serial") not in _NO_SERIAL and serial not in _NO_SERIAL
        if serials_known and entry["serial"] != serial:
            return False
        same_id = self.has_id(entry.get("uniqueId"))
        name_id = entry.get("nameBasedUniqueId")
        if name_id and raw.get("nameBasedUniqueId"):
            return name_id == raw["nameBasedUniqueId"] and (
                serials_known or same_id or name_ids.count(name_id) == 1
            )
        return same_id or (
            entry.get("name") == raw.get("serviceName")
            and entry.get("serial") == serial
            and entry.get("uuid") == raw.get("uuid")
        )

    # ---------------------------------------------------------------- values

    def _characteristics(self) -> list:
        return [c for c in self.raw.get("serviceCharacteristics") or [] if isinstance(c, dict)]

    def _formats(self) -> dict:
        return {c.get("type"): c.get("format") for c in self._characteristics() if c.get("type")}

    def value(self, typ: str) -> Any:
        """Current value of one characteristic, bools as true/false. The ``values`` map first,
        then the characteristic itself, since the UI fills both from the same read."""
        value = (self.raw.get("values") or {}).get(typ)
        fmt = None
        for c in self._characteristics():
            if c.get("type") == typ:
                fmt = c.get("format")
                if value is None:
                    value = c.get("value")
                break
        return normalize(fmt, value)

    def state(self) -> dict:
        """Current state for listings: no plumbing, no listing-only noise."""
        formats = self._formats()
        values = self.raw.get("values")
        if isinstance(values, dict) and values:
            items = values.items()
        else:
            items = ((c.get("type"), c.get("value")) for c in self._characteristics() if c.get("canRead"))
        out = {}
        for key, value in items:
            if not key or value is None or key in _LIST_SKIP or _internal(key, formats.get(key)):
                continue
            out[key] = normalize(formats.get(key), value)
        return out

    @property
    def fault_note(self) -> str:
        """Why ``fault`` is true, "" when it is not. StatusFault 1 (general fault) wins over
        StatusActive false (an optional sensor characteristic; a missing one is no fault). These
        are the only fault signals read here. A device that does not answer at all is something
        else, see ``not_responding``. A StatusActive that did not answer is no fault either, since
        false is also HomeKit's default for it."""
        if _int_or_none(self.value("StatusFault")) == 1:
            return _STATUS_FAULT_NOTE
        inactive = _int_or_none(self.value("StatusActive")) == 0
        if inactive and "StatusActive" not in self.not_responding():
            return _STATUS_ACTIVE_NOTE
        return ""

    @property
    def fault(self) -> bool:
        return bool(self.fault_note)

    def not_responding(self) -> list[str]:
        """The characteristics that did not answer the last read, HomeKit's "No Response".
        hap-client 5.4.0 and later (UI 5.30.0) put the HAP status on each one when one accessory is
        read or written (refreshServiceCharacteristics() in src/index.ts). Listings and UI 5.29 have
        none. A write-only one never counts: 5.4.0 reads it back after a write, which always fails."""
        return [
            c["type"] for c in self._characteristics()
            if c.get("type") and c.get("canRead") and c.get("status")
        ]

    def not_read_back(self, typ: str) -> bool:
        """Whether a write answer shows that this characteristic was never read back: the device
        plugin refused the write, or the read-back failed. hap-client 5.5.0 and later (UI 5.30.2)
        give it a status once a write is accepted and read back (setCharacteristic() in
        src/index.ts). That release also brought ``legacyUniqueId``. Older ones cannot tell, so
        this is False there."""
        return bool(self.old_id) and any(
            c.get("type") == typ and c.get("canRead") and c.get("status") is None
            for c in self._characteristics()
        )

    def writable(self) -> dict[str, dict]:
        """Every writable characteristic by type, plumbing included (the UI accepts it)."""
        return {c["type"]: c for c in self._characteristics() if c.get("canWrite") and c.get("type")}

    def settable(self) -> list[str]:
        """Writable characteristics worth offering: no plumbing."""
        return [t for t, c in self.writable().items() if not _internal(t, c.get("format"))]

    # ---------------------------------------------------------------- names

    @property
    def configured_name(self) -> str:
        value = self.value("ConfiguredName")
        return str(value).strip() if value is not None else ""

    def other_names(self) -> list[str]:
        """Names besides serviceName that the user may know the accessory by."""
        seen = {self.name.lower()}
        out = []
        for name in (self.configured_name, self.ui_name.strip()):
            if name and name.lower() not in seen:
                seen.add(name.lower())
                out.append(name)
        return out

    def names(self) -> list[str]:
        return [self.name] + self.other_names()

    def matches(self, query: str) -> bool:
        """Every word of the query appears in a name, the type, the bridge or the room."""
        hay = " ".join(
            str(x or "") for x in (
                self.name, self.raw.get("humanType"), self.hap_type,
                (self.raw.get("accessoryInformation") or {}).get("Name"),
                self.bridge, self.room, *self.other_names(),
            )
        ).lower()
        return all(_word_in(part, hay) for part in query.lower().split())

    # ---------------------------------------------------------------- output

    def row(self) -> dict:
        """Short form for listings."""
        row = {"id": self.id, "name": self.name, "type": self.type, "values": self.state()}
        settable = self.settable()
        if self.read_only:
            row["read_only"] = True
            row["writable"] = []
        elif settable:
            row["writable"] = settable
        if self.bridge:
            row["bridge"] = self.bridge
        if self.room:
            row["room"] = self.room
        aliases = self.other_names()
        if aliases:
            row["other_names"] = aliases
        if self.fault:
            row["fault"] = True
        return row

    def detail(self) -> dict:
        """Long form for one accessory: every characteristic with its limits."""
        chars = []
        for c in self._characteristics():
            if _internal(c.get("type"), c.get("format")):
                continue
            entry = {
                "type": c.get("type"),
                "value": normalize(c.get("format"), c.get("value")),
                "format": c.get("format"),
                "read": bool(c.get("canRead")),
                "write": bool(c.get("canWrite")) and not self.read_only,
            }
            for src, dst in (
                ("unit", "unit"), ("minValue", "min"), ("maxValue", "max"),
                ("minStep", "step"), ("validValues", "valid_values"),
            ):
                if c.get(src) is not None:
                    entry[dst] = c.get(src)
            chars.append(entry)
        out = {"id": self.id, "name": self.name, "type": self.type, "bridge": self.bridge,
               "characteristics": chars}
        if self.room:
            out["room"] = self.room
        aliases = self.other_names()
        if aliases:
            out["other_names"] = aliases
        if self.read_only:
            out["read_only"] = True
        if self.fault:
            out["fault"] = True
            out["fault_note"] = self.fault_note
        shown = {c["type"] for c in chars}
        not_responding = [t for t in self.not_responding() if t in shown]
        if not_responding:
            out["not_responding"] = not_responding
            out["not_responding_note"] = NOT_RESPONDING_NOTE
        info = self.raw.get("accessoryInformation") or {}
        meta = {k: info.get(k) for k in ("Manufacturer", "Model") if info.get(k)}
        if meta:
            out["device"] = meta
        return out

    def tv_parts(self, others: list["Accessory"]) -> dict:
        """The inputs and speaker of a Television: services on the same accessory and bridge.

        Switching input means writing an input's Identifier to the TV's ActiveIdentifier, and
        the inputs are separate services, so the agent needs them side by side.
        """
        if self.hap_type != "Television":
            return {}
        inputs = []
        for s in others:
            if not s.is_input_of(self):
                continue
            entry = {"identifier": _int_or_none(s.value("Identifier")), "name": s.configured_name or s.name}
            if _int_or_none(s.value("CurrentVisibilityState")) == 1:
                entry["hidden"] = True
            inputs.append(entry)
        inputs.sort(key=lambda e: (e["identifier"] is None, e["identifier"] or 0))
        out: dict = {}
        if inputs:
            out["inputs"] = inputs
        speaker = next((s for s in others if s.hap_type == "TelevisionSpeaker" and self.same_device(s)), None)
        if speaker:
            out["speaker"] = {"id": speaker.id, "name": speaker.name}
        return out
