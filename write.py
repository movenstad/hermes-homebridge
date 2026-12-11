"""Writing one characteristic on one accessory.

``write()`` is the only code that sends a PUT, so every write path (``hb_set`` today, batches
and scenes later) gets the same name matching, value coercion, unlock/open/disarm guard and
read-back. It never raises for Homebridge errors; it returns the outcome, so a caller that
writes to many accessories can report each one.
"""

from __future__ import annotations

from typing import Any

from .accessory import FAULT_NOTE, Accessory, normalize
from .client import HomebridgeClient, HomebridgeError
from .settings import CONFIG_PATH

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


def write(
    client: HomebridgeClient,
    acc: Accessory,
    characteristic: str,
    value: Any,
    *,
    allow_unsecure: bool,
) -> dict:
    """Set one characteristic and read it back. Returns the tool's answer for this accessory:
    ``success`` with ``before`` and ``now``, or an ``error`` (not writable, ``blocked`` by the
    guard, or refused by Homebridge)."""
    writable = acc.writable()
    name = characteristic.strip()
    if name not in writable:
        # match case-insensitively before the guard, so "locktargetstate" is guarded too
        name = next((t for t in writable if t.lower() == name.lower()), "")
    if not name:
        return {
            "error": f"{acc.name} has no writable '{characteristic}'.",
            "writable": sorted(acc.settable()),
        }
    fmt = writable[name].get("format")
    value = coerce(value, fmt)
    if is_unsecure(name, value) and not allow_unsecure:
        return {
            "error": f"Refused: setting {name} to {value!r} would unlock, open or disarm "
                     f"'{acc.name}'. This plugin blocks that by default. The user can allow it "
                     f"with: hermes config set {CONFIG_PATH}.allow_unsecure_actions true",
            "blocked": True,
        }
    before = acc.value(name)
    try:
        updated = acc.refreshed(client.set_characteristic(acc.id, name, value))
    except HomebridgeError as exc:
        return {"error": str(exc), "accessory": acc.name, "id": acc.id, "characteristic": name}
    read_back = updated is not acc
    out = {
        "success": True,
        "accessory": acc.name,
        "id": acc.id,
        "characteristic": name,
        "requested": normalize(fmt, value),
        "note": READ_BACK_NOTE,
        "before": before,
        "now": updated.value(name) if read_back else None,
        "values": updated.state() if read_back else None,
    }
    if updated.fault:
        out["fault"] = True
        out["fault_note"] = FAULT_NOTE
    return out
