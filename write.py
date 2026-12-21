"""Writing one characteristic on one accessory.

``write()`` is the only code that sends a PUT, so every write path (``hb_set``, batches in
``batch.py``, scenes later) gets the same name matching, value coercion, unlock/open/disarm
guard and read-back. ``write_and_read_back()`` is the same write that also hands back the
updated accessory. Neither raises for Homebridge errors; they return the outcome, so a caller
that writes to many accessories can report each one.
"""

from __future__ import annotations

from typing import Any

from .accessory import Accessory, normalize
from .accessory_filter import READ_ONLY
from .client import HomebridgeClient, HomebridgeError, UnconfirmedWrite
from .settings import set_hint

# Writes that make the home less secure. Blocked unless the user turns on the
# allow_unsecure_actions setting. Values from HAP-NodeJS CharacteristicDefinitions.ts:
#   LockTargetState:           0 = unsecured (unlock), 1 = secured
#   TargetDoorState:           0 = open, 1 = closed (garage doors)
#   SecuritySystemTargetState: 0 stay, 1 away, 2 night, 3 disarm
_UNSECURE_WRITES: dict[str, set] = {
    "LockTargetState": {0},
    "TargetDoorState": {0},
    "SecuritySystemTargetState": {3},
}

READ_BACK_NOTE = (
    "before/now are Homebridge's view of the device, as current as the device plugin's own "
    "status updates."
)


def coerce(value: Any, fmt: Any) -> Any:
    """Accept the strings a model tends to send ("true", "50", "21.5").

    String characteristics (ConfiguredName and the like) keep the string as given: the UI
    passes a string format through untouched (setAccessoryCharacteristic in
    homebridge-config-ui-x accessories.service.ts), so "21" must not become a number here.
    """
    if not isinstance(value, str) or fmt == "string":
        return value
    v = value.strip()
    low = v.lower()
    if low in {"true", "on", "yes"}:
        return True
    if low in {"false", "off", "no"}:
        return False
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        return v


def is_unsecure(characteristic: str, value: Any) -> bool:
    blocked = _UNSECURE_WRITES.get(characteristic)
    if not blocked:
        return False
    if isinstance(value, bool):
        value = int(value)
    try:
        return int(value) in blocked
    except (TypeError, ValueError):
        return False


def writable_name(acc: Accessory, characteristic: str) -> str:
    """The accessory's own spelling of a writable characteristic, matched case-insensitively,
    or "" when it has none by that name."""
    writable = acc.writable()
    name = characteristic.strip()
    if name in writable:
        return name
    return next((t for t in writable if t.lower() == name.lower()), "")


def requested(acc: Accessory, characteristic: str, value: Any) -> Any:
    """The value as ``write()`` would send it, reported the way read-backs are (bools as
    true/false). Unchanged when the accessory has no such writable characteristic."""
    name = writable_name(acc, characteristic)
    if not name:
        return value
    fmt = acc.writable()[name].get("format")
    return normalize(fmt, coerce(value, fmt))


def write(
    client: HomebridgeClient,
    acc: Accessory,
    characteristic: str,
    value: Any,
    *,
    allow_unsecure: bool,
) -> dict:
    """Set one characteristic and read it back. Returns the tool's answer for this accessory:
    ``success`` with ``before`` and ``now``, ``unconfirmed`` when Homebridge took the write but
    its answer does not show the result, or an ``error`` (``blocked`` and ``read_only`` by
    the accessory filter, not writable, ``blocked`` by the guard, or refused by Homebridge)."""
    return write_and_read_back(client, acc, characteristic, value, allow_unsecure=allow_unsecure)[0]


def write_and_read_back(
    client: HomebridgeClient,
    acc: Accessory,
    characteristic: str,
    value: Any,
    *,
    allow_unsecure: bool,
) -> tuple[dict, Accessory]:
    """``write()``, plus the accessory as the read-back shows it (``acc`` itself when there was
    no read-back), so a batch can start the next change to it from there."""
    # Read-only (the accessory filter's verdict, set by Home) comes first: before matching
    # names and before the guard, so the answer never suggests allow_unsecure_actions.
    if acc.read_only:
        return {
            "error": f"Refused: '{acc.name}' is read-only. It matches '{acc.read_only_pattern}' in "
                     f"{READ_ONLY}, so Hermes can read it but never change it. This is the user's "
                     f"setting. They can change it with: {set_hint(READ_ONLY)}",
            "blocked": True,
            "read_only": True,
        }, acc
    writable = acc.writable()
    name = writable_name(acc, characteristic)
    # matched case-insensitively before the guard, so "locktargetstate" is guarded too
    if not name:
        return {
            "error": f"{acc.name} has no writable '{characteristic}'.",
            "writable": sorted(acc.settable()),
        }, acc
    fmt = writable[name].get("format")
    value = coerce(value, fmt)
    if is_unsecure(name, value) and not allow_unsecure:
        return {
            "error": f"Refused: setting {name} to {value!r} would unlock, open or disarm "
                     f"'{acc.name}'. This plugin blocks that by default. The user can allow it "
                     f"with: {set_hint('allow_unsecure_actions')} true",
            "blocked": True,
        }, acc
    before = acc.value(name)
    try:
        updated = acc.refreshed(client.set_characteristic(acc.id, name, value))
    except UnconfirmedWrite as exc:
        return {
            "unconfirmed": True,
            "accessory": acc.name,
            "id": acc.id,
            "characteristic": name,
            "requested": normalize(fmt, value),
            "note": str(exc),
            "before": before,
        }, acc
    except HomebridgeError as exc:
        return {"error": str(exc), "accessory": acc.name, "id": acc.id, "characteristic": name}, acc
    out = {
        "success": True,
        "accessory": acc.name,
        "id": acc.id,
        "characteristic": name,
        "requested": normalize(fmt, value),
        "note": READ_BACK_NOTE,
        "before": before,
        "now": updated.value(name),  # None for a write-only characteristic
        "values": updated.state(),
    }
    if updated.fault:
        out["fault"] = True
        out["fault_note"] = updated.fault_note
    return out, updated
