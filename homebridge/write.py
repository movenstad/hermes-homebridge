"""Writing one characteristic on one accessory.

``write()`` is the only code that sends a PUT, so every write path (``hb_set``, batches in
``batch.py``, scenes later) gets the same name matching, value coercion and checks,
unlock/open/disarm guard and read-back. ``describe()`` builds the fields every answer about one
change shares. ``refusal()`` holds the checks, which the approval (``approval.py``) also asks
before the user sees anything. ``write_and_read_back()`` is the same write that also hands back the
updated accessory. Neither raises for Homebridge errors; they return the outcome, so a caller
that writes to many accessories can report each one. ``unexpected()`` is the outcome when the
plugin itself fails halfway.
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any, Optional

from .accessory import NOT_RESPONDING_NOTE, Accessory, normalize
from .accessory_filter import READ_ONLY
from .client import MAY_HAVE_CHANGED, HomebridgeClient, HomebridgeError, UnconfirmedWrite
from .settings import list_hint, set_hint

logger = logging.getLogger(__name__)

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
# TargetPosition is 0 to 100. HAP-NodeJS ServiceDefinitions.ts has it on Door, Window and
# WindowCovering. Only 0 is closed (door.manage.component.html in homebridge-config-ui-x), so
# anything else opens a Door or Window. Blinds are not guarded.
_OPENING_SERVICES = {"Door", "Window"}

READ_BACK_NOTE = (
    "before/now are Homebridge's view of the device, as current as the device plugin's own "
    "status updates."
)
DIFFERS_NOTE = (
    "differs: the read-back does not show the requested value. Do not report the change as done. "
    "Read the accessory again, or say that it did not take."
)


_INT_FORMATS = {"int", "uint8", "uint16", "uint32", "uint64"}
# A plain decimal number. Anything else ("0abc", "1_0", "inf") stays a string and is refused for
# numeric formats: the UI's Number.parseInt would read "0abc" as 0, an unlock.
_NUMBER = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?")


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
    if not _NUMBER.fullmatch(v):
        return v
    try:
        return int(v)
    except ValueError:
        return float(v)


def checked(value: Any, char: dict) -> Any:
    """The value as ``write()`` sends it: coerced, then checked against the characteristic's
    format, minValue, maxValue, minStep and validValues (as hap-client passes them on).
    Raises ValueError saying what is wrong. Formats other than bool, string and numbers
    (tlv8, data) go through unchecked."""
    fmt = char.get("format")
    value = coerce(value, fmt)
    if isinstance(value, int) and abs(value) >= 2**64:  # above uint64; float() raises on huge ones
        raise ValueError("must be a smaller number")
    if fmt == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        raise ValueError("must be true or false")
    if fmt == "string":
        if not isinstance(value, str):
            raise ValueError("must be a string")
        return value
    if fmt not in _INT_FORMATS and fmt != "float":
        # a guarded characteristic (TargetPosition on blinds too) with a format HAP never gives
        # it: only a plain whole number goes through, even with unlocking allowed, since
        # Homebridge might parse anything else
        if char.get("type") in {*_UNSECURE_WRITES, "TargetPosition"} and (
            isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value != int(value)
        ):
            raise ValueError("must be a whole number")
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("must be a number")
    if fmt in _INT_FORMATS:
        if value != int(value):  # "0.9" would otherwise become 0 somewhere down the line
            raise ValueError("must be a whole number")
        value = int(value)
    lo, hi, step = (
        v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
        for v in (char.get("minValue"), char.get("maxValue"), char.get("minStep"))
    )
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        raise ValueError(
            f"must be between {lo} and {hi}" if lo is not None and hi is not None
            else f"must be at least {lo}" if hi is None else f"must be at most {hi}"
        )
    valid = char.get("validValues")
    if isinstance(valid, list) and valid and value not in valid:
        raise ValueError(f"must be one of {valid}")
    if step and step > 0:
        # Refused by choice: HAP-NodeJS does not check minStep on client writes
        # (validateClientSuppliedValue), it only rounds plugin-side values onto this grid,
        # counted from minValue (validateUserInput).
        steps = (value - (lo or 0)) / step
        if not math.isfinite(steps):  # round() raises on infinity
            raise ValueError("must be a smaller number")
        if abs(steps - round(steps)) > 1e-6:
            raise ValueError(f"must be in steps of {step} from {lo or 0}")
    return value


def is_unsecure(service_type: str, characteristic: str, value: Any) -> bool:
    """Whether the write unlocks, opens or disarms. Fails closed: a guarded characteristic with
    a value that is not a whole number counts as unsecure. Only the requested value counts, since
    the current position may be old."""
    opening = characteristic == "TargetPosition" and service_type in _OPENING_SERVICES
    blocked = _UNSECURE_WRITES.get(characteristic)
    if not blocked and not opening:
        return False
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int):
        return True
    return value != 0 if opening else value in blocked


def writable_name(acc: Accessory, characteristic: str) -> str:
    """The accessory's own spelling of a writable characteristic, matched case-insensitively,
    or "" when it has none by that name."""
    writable = acc.writable()
    name = characteristic.strip()
    if name in writable:
        return name
    return next((t for t in writable if t.lower() == name.lower()), "")


def describe(acc: Accessory, characteristic: str, value: Any) -> dict:
    """The fields every answer about one change shares: which accessory and characteristic,
    the value as ``write()`` sends it (as given when it does not fit), and the value before."""
    name = writable_name(acc, characteristic)
    if name:
        char = acc.writable()[name]
        try:
            value = normalize(char.get("format"), checked(value, char))
        except ValueError:
            if isinstance(value, float) and not math.isfinite(value):
                value = repr(value)  # NaN and Infinity are not valid JSON
    name = name or characteristic
    return {
        "accessory": acc.name,
        "id": acc.id,
        "characteristic": name,
        "requested": value,
        "before": acc.value(name),
    }


def unexpected(acc: Accessory, characteristic: str, value: Any) -> dict:
    """The answer for a change that raised something nobody planned for, logged with its
    traceback. Call it from the ``except`` block. The write may have been sent, so this is
    ``unconfirmed``."""
    logger.exception("Changing an accessory failed")
    try:
        change = describe(acc, characteristic, value)
    except Exception:  # what went wrong may be in here too
        change = {"accessory": acc.name, "id": acc.id, "characteristic": characteristic,
                  "requested": value, "before": None}
    return {
        "unconfirmed": True,
        **change,
        "note": f"The plugin hit an unexpected error during this change. {MAY_HAVE_CHANGED}",
    }


def refusal(acc: Accessory, characteristic: str, value: Any, *, allow_unsecure: bool) -> Optional[dict]:
    """The tool's answer for a change that ``write()`` does not send, None when it sends it."""
    # Read-only (the accessory filter's verdict, set by Home) comes first: before matching
    # names and before the guard, so the answer never suggests allow_unsecure_actions.
    if acc.read_only:
        return {
            "error": f"Refused: '{acc.name}' is read-only. It matches '{acc.read_only_pattern}' in "
                     f"{READ_ONLY}, so Hermes can read it but never change it. This is the user's "
                     f"setting. They can change it by setting the whole list again: {list_hint(READ_ONLY)}",
            "blocked": True,
            "read_only": True,
        }
    # matched case-insensitively before the guard, so "locktargetstate" is guarded too
    name = writable_name(acc, characteristic)
    if not name:
        return {
            "error": f"{acc.name} has no writable '{characteristic}'.",
            "writable": sorted(acc.settable()),
        }
    try:
        value = checked(value, acc.writable()[name])
    except ValueError as exc:
        return {
            "error": f"Not sent: {name} on '{acc.name}' {exc}, not {value!r}.",
            "accessory": acc.name, "id": acc.id, "characteristic": name,
        }
    if is_unsecure(acc.hap_type, name, value) and not allow_unsecure:
        return {
            "error": f"Refused: setting {name} to {value!r} would unlock, open or disarm "
                     f"'{acc.name}'. This plugin blocks that by default. The user can allow it "
                     f"with: {set_hint('allow_unsecure_actions')} true",
            "blocked": True,
        }
    return None


def write(
    client: HomebridgeClient,
    acc: Accessory,
    characteristic: str,
    value: Any,
    *,
    allow_unsecure: bool,
) -> dict:
    """Set one characteristic and read it back. Returns the tool's answer for this accessory:
    ``success`` with ``before`` and ``now`` (``differs`` when ``now`` is not the requested value),
    ``unconfirmed`` when the write may have reached Homebridge but no clear answer came back, or an
    ``error`` (``blocked`` and ``read_only`` by the accessory filter, not writable, ``blocked`` by
    the guard, never sent, or refused by Homebridge)."""
    try:
        return write_and_read_back(client, acc, characteristic, value, allow_unsecure=allow_unsecure)[0]
    except Exception:
        return unexpected(acc, characteristic, value)


def write_and_read_back(
    client: HomebridgeClient,
    acc: Accessory,
    characteristic: str,
    value: Any,
    *,
    allow_unsecure: bool,
) -> tuple[dict, Accessory]:
    """``write()``, plus the accessory as the read-back shows it (``acc`` itself when there was
    no read-back), so a batch can start the next change to it from there. Unexpected errors come
    through: the caller turns them into a result with ``unexpected()``."""
    refused = refusal(acc, characteristic, value, allow_unsecure=allow_unsecure)
    if refused:
        return refused, acc
    name = writable_name(acc, characteristic)
    value = checked(value, acc.writable()[name])
    change = describe(acc, name, value)
    try:
        updated = acc.refreshed(client.set_characteristic(acc.id, name, value))
    except UnconfirmedWrite as exc:
        return {"unconfirmed": True, **change, "note": str(exc)}, acc
    except HomebridgeError as exc:
        return {"error": str(exc), "accessory": acc.name, "id": acc.id, "characteristic": name}, acc
    values = updated.state()
    not_responding = [t for t in updated.not_responding() if t == name or t in values]
    if name in not_responding:
        note = f"{name} did not respond to the read-back. {MAY_HAVE_CHANGED}"
        out = {"unconfirmed": True, **change, "note": note}
    elif updated.not_read_back(name):
        note = f"The device plugin refused the write, or the read-back failed. {MAY_HAVE_CHANGED}"
        out = {"unconfirmed": True, **change, "note": note}
    else:
        now = updated.value(name)  # None for a write-only characteristic
        out = {"success": True, **change, "note": READ_BACK_NOTE, "now": now, "values": values}
        if now is not None and now != change["requested"]:
            out["differs"] = True
            out["note"] += " " + DIFFERS_NOTE
    if not_responding:
        out["not_responding"] = not_responding
        out["not_responding_note"] = NOT_RESPONDING_NOTE
    if updated.fault:
        out["fault"] = True
        out["fault_note"] = updated.fault_note
    return out, updated
