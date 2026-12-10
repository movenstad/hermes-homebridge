"""Tool handlers and the logic behind the /homebridge command.

Every handler takes ``(args, **kwargs)`` and returns a JSON string, errors included.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import ssl
import threading
from typing import Any, Callable, Optional

from .client import HomebridgeClient, HomebridgeError

logger = logging.getLogger(__name__)

DEFAULT_URL = "http://homebridge.local:8581"
URL_ENV = "HOMEBRIDGE_URL"
USER_ENV = "HOMEBRIDGE_USERNAME"
PASSWORD_ENV = "HOMEBRIDGE_PASSWORD"

_UNIQUE_ID = re.compile(r"^[0-9a-f]{64}$")

# Writes that make the home less secure. Blocked unless the user turns on
# plugins.entries.hermes-homebridge.settings.allow_unsecure_actions.
#   LockTargetState:           0 = unsecured (unlock), 1 = secured
#   TargetDoorState:           0 = open, 1 = closed (garage doors)
#   SecuritySystemTargetState: 0 stay, 1 away, 2 night, 3 disarm
_UNSECURE_WRITES: dict[str, set] = {
    "LockTargetState": {0},
    "TargetDoorState": {0},
    "SecuritySystemTargetState": {3},
}

NO_ROOMS = (
    "No rooms are set up for the Homebridge user Hermes logs in as. Rooms come from the "
    "Homebridge UI Accessories page and are kept per UI user: log in to the UI as that user "
    "and drag the accessories into rooms. Until then, filter with query instead."
)

# Values that only describe the service, not its state.
_SKIP_VALUES = {"Name", "ConfiguredName", "Identify"}

# Services the UI's Accessories page hides too (hiddenTypes in its accessories.service.ts),
# minus InputSource, whose names the agent needs to switch TV inputs.
_HIDDEN_SERVICE_TYPES = {
    "ProtocolInformation", "LockManagement", "CameraRTPStreamManagement",
    "NFCAccess", "BridgedNode", "History",
}

# HAP plumbing with no meaning to a person: binary TLV blobs (transition setup, camera and
# NFC config) and the transition counter that goes with them. Hidden everywhere.
_INTERNAL_FORMATS = {"tlv8", "data"}
_INTERNAL_TYPES = {"CharacteristicValueActiveTransitionCount"}

# Left out of listings only, still shown by hb_get_accessory. homebridge-hue adds the first
# two: Resource is the bridge's own path (/lights/1), BrightnessChange a relative dimmer that
# always reads 0. StatusFault becomes the "fault" flag instead.
_LIST_SKIP = {"Resource", "BrightnessChange", "StatusFault"}

FAULT_NOTE = (
    "The device reports a fault (StatusFault 1). For many plugins, Hue among them, that means "
    "it is unreachable, for example powered off at the wall. Its other values are the last "
    "known ones and may be stale."
)


def has_fault(service: dict) -> bool:
    """StatusFault 1 (general fault). It is the only fault signal the UI API passes on: when a
    device does not answer at all (HomeKit's "No Response"), hap-client keeps the last values
    without saying so."""
    value = (service.get("values") or {}).get("StatusFault")
    if value is None:
        for c in service.get("serviceCharacteristics") or []:
            if c.get("type") == "StatusFault":
                value = c.get("value")
    try:
        return int(value) == 1
    except (TypeError, ValueError):
        return False


# ------------------------------------------------------------------ settings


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

    @property
    def timeout(self) -> float:
        try:
            return max(3.0, float(self._config("timeout_seconds", 25)))
        except (TypeError, ValueError):
            return 25.0


_clients: dict[str, HomebridgeClient] = {}
_clients_lock = threading.Lock()


def ssl_context(settings: Settings) -> Optional[ssl.SSLContext]:
    """None means the system defaults (verify against the system CAs)."""
    if not settings.verify_ssl:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if settings.ca_file:
        try:
            return ssl.create_default_context(cafile=settings.ca_file)
        except (OSError, ssl.SSLError) as exc:
            raise HomebridgeError(
                f"Could not load the certificate in ca_file ({settings.ca_file}): {exc}"
            ) from None
    return None


def get_client(settings: Settings) -> HomebridgeClient:
    """One client per connection setup, so the login token is reused across calls."""
    url, user, password = settings.url, settings.username, settings.password
    tls = f"{settings.verify_ssl}|{settings.ca_file}"
    key = hashlib.sha256("\0".join((url, user, password, tls)).encode()).hexdigest()
    with _clients_lock:
        client = _clients.get(key)
        if client is None:
            client = HomebridgeClient(url, user, password, ssl_context=ssl_context(settings))
            _clients[key] = client
        client.timeout = settings.timeout
        return client


def is_configured(settings: Optional[Settings] = None) -> bool:
    """Credentials, or at least a URL: a UI without authentication needs no credentials."""
    settings = settings or Settings()
    try:
        return bool(settings.username and settings.password) or bool(settings.configured_url)
    except Exception:
        return False


# ------------------------------------------------------------------ shaping


def _bridge_name(service: dict) -> str:
    inst = service.get("instance") or {}
    return str(inst.get("displayName") or inst.get("name") or "")


def _formats(service: dict) -> dict:
    return {
        c.get("type"): c.get("format")
        for c in service.get("serviceCharacteristics") or []
        if c.get("type")
    }


def _norm(fmt: Any, value: Any) -> Any:
    """HAP sends bool characteristics as 1/0. Report them as true/false, like the input."""
    if fmt == "bool" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    return value


def _internal(typ: Any, fmt: Any) -> bool:
    return typ in _SKIP_VALUES or typ in _INTERNAL_TYPES or fmt in _INTERNAL_FORMATS


def _values(service: dict) -> dict:
    """Current state for listings: no plumbing, no listing-only noise."""
    out = {}
    formats = _formats(service)
    values = service.get("values")
    if isinstance(values, dict) and values:
        items = values.items()
    else:
        items = (
            (c.get("type"), c.get("value"))
            for c in service.get("serviceCharacteristics") or []
            if c.get("canRead")
        )
    for key, value in items:
        if not key or value is None or key in _LIST_SKIP or _internal(key, formats.get(key)):
            continue
        out[key] = _norm(formats.get(key), value)
    return out


def summarize(service: dict) -> dict:
    """Short form for listings."""
    writable = [
        c.get("type")
        for c in service.get("serviceCharacteristics") or []
        if c.get("canWrite") and not _internal(c.get("type"), c.get("format"))
    ]
    row = {
        "id": service.get("uniqueId"),
        "name": service.get("serviceName"),
        "type": service.get("humanType") or service.get("type"),
        "values": _values(service),
    }
    if writable:
        row["writable"] = writable
    bridge = _bridge_name(service)
    if bridge:
        row["bridge"] = bridge
    if service.get(ROOM_KEY):
        row["room"] = service[ROOM_KEY]
    aliases = other_names(service)
    if aliases:
        row["other_names"] = aliases
    if has_fault(service):
        row["fault"] = True
    return row


def detail(service: dict) -> dict:
    """Long form for one accessory: every characteristic with its limits."""
    chars = []
    for c in service.get("serviceCharacteristics") or []:
        if _internal(c.get("type"), c.get("format")):
            continue
        entry = {
            "type": c.get("type"),
            "value": _norm(c.get("format"), c.get("value")),
            "format": c.get("format"),
            "read": bool(c.get("canRead")),
            "write": bool(c.get("canWrite")),
        }
        for src, dst in (
            ("unit", "unit"),
            ("minValue", "min"),
            ("maxValue", "max"),
            ("minStep", "step"),
            ("validValues", "valid_values"),
        ):
            if c.get(src) is not None:
                entry[dst] = c.get(src)
        chars.append(entry)
    info = service.get("accessoryInformation") or {}
    out = {
        "id": service.get("uniqueId"),
        "name": service.get("serviceName"),
        "type": service.get("humanType") or service.get("type"),
        "bridge": _bridge_name(service),
        "characteristics": chars,
    }
    if service.get(ROOM_KEY):
        out["room"] = service[ROOM_KEY]
    aliases = other_names(service)
    if aliases:
        out["other_names"] = aliases
    if has_fault(service):
        out["fault"] = True
        out["fault_note"] = FAULT_NOTE
    meta = {k: info.get(k) for k in ("Manufacturer", "Model") if info.get(k)}
    if meta:
        out["device"] = meta
    return out


def _int_or_none(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def tv_parts(tv: dict, services: list) -> dict:
    """The inputs and speaker of a Television: services on the same accessory and bridge.

    Switching input means writing an input's Identifier to the TV's ActiveIdentifier, and the
    inputs are separate services, so the agent needs them side by side.
    """
    def same_accessory(s: dict) -> bool:
        return (
            s.get("aid") == tv.get("aid")
            and (s.get("instance") or {}).get("username") == (tv.get("instance") or {}).get("username")
        )

    inputs = []
    for s in services:
        if s.get("type") != "InputSource" or not same_accessory(s):
            continue
        values = s.get("values") or {}
        entry = {
            "identifier": _int_or_none(values.get("Identifier")),
            "name": _configured_name(s) or s.get("serviceName"),
        }
        if _int_or_none(values.get("CurrentVisibilityState")) == 1:
            entry["hidden"] = True
        inputs.append(entry)
    inputs.sort(key=lambda e: (e["identifier"] is None, e["identifier"] or 0))
    out: dict = {}
    if inputs:
        out["inputs"] = inputs
    speaker = next(
        (s for s in services if s.get("type") == "TelevisionSpeaker" and same_accessory(s)), None
    )
    if speaker:
        out["speaker"] = {"id": speaker.get("uniqueId"), "name": speaker.get("serviceName")}
    return out


def _visible(services: list) -> list:
    return [
        s for s in services
        if isinstance(s, dict) and not s.get("hidden") and s.get("uniqueId")
        and s.get("type") not in _HIDDEN_SERVICE_TYPES
    ]


# ------------------------------------------------------------------ names and rooms
#
# Homebridge names a service after its HAP Name characteristic, set by the device plugin.
# Renaming in Apple Home mostly stays inside HomeKit. Two other names do reach Homebridge:
#   - ConfiguredName, which Apple Home writes back where the service has it (TVs and their
#     inputs always do, some plugins add it to other services)
#   - customName from the Homebridge UI's Accessories page
# Rooms and customName come from the UI layout (GET /api/accessories/layout). The UI keeps
# one layout per UI user, so these are the ones of the user Hermes logs in as. Apple Home
# rooms never reach Homebridge. Results are stored on each service under these keys.

ROOM_KEY = "_room"
CUSTOM_NAME_KEY = "_custom_name"
LAYOUT_KEY = "_layout_read"


def _configured_name(service: dict) -> str:
    value = (service.get("values") or {}).get("ConfiguredName")
    if value is None:
        for c in service.get("serviceCharacteristics") or []:
            if c.get("type") == "ConfiguredName":
                value = c.get("value")
    return str(value).strip() if value is not None else ""


def other_names(service: dict) -> list[str]:
    """Names besides serviceName that the user may know the accessory by."""
    seen = {str(service.get("serviceName") or "").strip().lower()}
    out = []
    for name in (_configured_name(service), str(service.get(CUSTOM_NAME_KEY) or "").strip()):
        if name and name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return out


def _names(service: dict) -> list[str]:
    return [str(service.get("serviceName") or "")] + other_names(service)


def _layout_matches(entry: dict, service: dict) -> bool:
    """Same order as the UI's servicesMatch(): nameBasedUniqueId, uniqueId, then name fields."""
    bridge = (service.get("instance") or {}).get("username")
    uid = str(service.get("uniqueId") or "")
    if service.get("protocol") == "matter" or uid.startswith("matter:"):
        return entry.get("uniqueId") == uid and entry.get("bridge") == bridge
    if entry.get("nameBasedUniqueId") and service.get("nameBasedUniqueId"):
        return entry["nameBasedUniqueId"] == service["nameBasedUniqueId"]
    if uid and entry.get("uniqueId") == uid:
        return True
    return (
        entry.get("name") == service.get("serviceName")
        and entry.get("serial") == (service.get("accessoryInformation") or {}).get("Serial Number")
        and entry.get("bridge") == bridge
        and entry.get("uuid") == service.get("uuid")
    )


def apply_layout(layout: Any, services: list) -> list[str]:
    """Set the UI name and room on each service; return the room names in layout order.

    Any rename in the UI saves a layout, so one default room holding everything is not a
    room setup. Rooms count once there are two or more; then services that are not placed
    anywhere sit in the default room, as in the UI. Otherwise this returns [] and sets no
    rooms.
    """
    rooms = [r for r in layout or [] if isinstance(r, dict) and r.get("name")]
    has_rooms = len(rooms) > 1 and any(r.get("services") for r in rooms)
    default = next((r for r in rooms if r.get("isDefault")), rooms[0] if rooms else None)
    for service in services:
        service[LAYOUT_KEY] = True
        room, entry = default, None
        for r in rooms:
            entry = next(
                (e for e in r.get("services") or []
                 if isinstance(e, dict) and e.get("name") and _layout_matches(e, service)),
                None,
            )
            if entry:
                room = r
                break
        if entry and str(entry.get("customName") or "").strip():
            service[CUSTOM_NAME_KEY] = str(entry["customName"]).strip()
        if has_rooms and room:
            service[ROOM_KEY] = str(room["name"])
    return [str(r["name"]) for r in rooms] if has_rooms else []


def _load_layout(client: HomebridgeClient, services: list) -> list[str]:
    """Attach rooms and UI names if the UI can tell us. Both are extras, so a failure only
    loses them."""
    try:
        return apply_layout(client.get_layout(), services)
    except HomebridgeError as exc:
        logger.debug("hermes-homebridge: no layout: %s", exc)
        return []


def _in_room(service: dict, room: str) -> bool:
    return str(service.get(ROOM_KEY) or "").lower() == room.strip().lower()


def _word_in(part: str, hay: str) -> bool:
    # "lights" should find a Lightbulb, "lamps" a lamp
    return part in hay or (len(part) > 3 and part.endswith("s") and part[:-1] in hay)


def _matches(service: dict, query: str) -> bool:
    q = query.lower()
    hay = " ".join(
        str(x or "") for x in (
            service.get("serviceName"),
            service.get("humanType"),
            service.get("type"),
            (service.get("accessoryInformation") or {}).get("Name"),
            _bridge_name(service),
            service.get(ROOM_KEY),
            *other_names(service),
        )
    ).lower()
    return all(_word_in(part, hay) for part in q.split())


def resolve(client: HomebridgeClient, accessory: str) -> tuple[Optional[dict], Optional[dict]]:
    """Turn a uniqueId or a name into one service from the list.

    Returns ``(service, None)`` on a single match, or ``(None, error_payload)``.
    """
    accessory = (accessory or "").strip()
    if not accessory:
        return None, {"error": "No accessory given. Pass its id or name."}
    services = _visible(client.list_services())
    if _UNIQUE_ID.match(accessory.lower()):
        for s in services:
            if s.get("uniqueId") == accessory.lower():
                return s, None
        return None, {"error": f"No accessory with id {accessory}."}
    wanted = accessory.lower()

    def exact_matches() -> list:
        return [s for s in services if wanted in (n.lower() for n in _names(s))]

    exact = exact_matches()
    if len(exact) == 1:
        return exact[0], None
    # Only now is the layout worth a request: a UI name, "office lamp", or candidates that
    # show their room.
    _load_layout(client, services)
    exact = exact_matches()
    if len(exact) == 1:
        return exact[0], None
    candidates = exact or [s for s in services if _matches(s, accessory)]
    if len(candidates) == 1:
        return candidates[0], None
    if not candidates:
        return None, {
            "error": f"No accessory matches '{accessory}'. Call hb_list_accessories to see the names."
        }
    return None, {
        "error": f"'{accessory}' matches {len(candidates)} accessories. Use one of these ids.",
        "candidates": [summarize(s) for s in candidates[:20]],
    }


def _coerce(value: Any) -> Any:
    """Accept the strings a model tends to send ("true", "50", "21.5")."""
    if isinstance(value, str):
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
    return value


def _is_unsecure(characteristic: str, value: Any) -> bool:
    blocked = _UNSECURE_WRITES.get(characteristic)
    if not blocked:
        return False
    if isinstance(value, bool):
        value = int(value)
    try:
        return int(value) in blocked
    except (TypeError, ValueError):
        return False


# ------------------------------------------------------------------ handlers


def _ok(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _err(exc: Exception) -> str:
    return json.dumps({"error": str(exc)}, ensure_ascii=False)


def make_handlers(settings: Settings) -> dict[str, Callable[..., str]]:
    def list_accessories(args: dict, **kwargs) -> str:
        try:
            client = get_client(settings)
            services = _visible(client.list_services())
            rooms = _load_layout(client, services)
            query = str((args or {}).get("query") or "").strip()
            room = str((args or {}).get("room") or "").strip()
            if room:
                if not rooms:
                    return _ok({"error": NO_ROOMS})
                if not any(r.lower() == room.lower() for r in rooms):
                    return _ok({"error": f"No room called '{room}'.", "rooms": rooms})
                services = [s for s in services if _in_room(s, room)]
            if query:
                services = [s for s in services if _matches(s, query)]
            rows = [summarize(s) for s in services]
            order = {r: i for i, r in enumerate(rooms)}
            rows.sort(key=lambda r: (order.get(r.get("room"), -1), str(r.get("type")), str(r.get("name"))))
            if not rows and not query and not room:
                return _ok({
                    "count": 0,
                    "accessories": [],
                    "note": "Homebridge returned no accessories. Accessory control needs Homebridge "
                            "in insecure mode (Homebridge UI > Settings).",
                })
            out = {"count": len(rows), "accessories": rows}
            if rooms:
                out["rooms"] = rooms
            return _ok(out)
        except HomebridgeError as exc:
            return _err(exc)
        except Exception as exc:  # never raise into the agent loop
            logger.exception("hb_list_accessories failed")
            return _err(exc)

    def get_accessory(args: dict, **kwargs) -> str:
        try:
            client = get_client(settings)
            service, error = resolve(client, str((args or {}).get("accessory") or ""))
            if error:
                return _ok(error)
            fresh = client.get_service(service["uniqueId"])
            if isinstance(fresh, dict):
                if not service.get(LAYOUT_KEY):
                    _load_layout(client, [service])
                for key in (ROOM_KEY, CUSTOM_NAME_KEY):
                    if service.get(key):
                        fresh[key] = service[key]
            out = detail(fresh if isinstance(fresh, dict) else service)
            if service.get("type") == "Television":
                out.update(tv_parts(service, _visible(client.list_services())))
            return _ok(out)
        except HomebridgeError as exc:
            return _err(exc)
        except Exception as exc:
            logger.exception("hb_get_accessory failed")
            return _err(exc)

    def set_characteristic(args: dict, **kwargs) -> str:
        try:
            args = args or {}
            characteristic = str(args.get("characteristic") or "").strip()
            if not characteristic:
                return _ok({"error": "No characteristic given (for example On, Brightness, TargetTemperature)."})
            if "value" not in args:
                return _ok({"error": "No value given."})
            value = _coerce(args.get("value"))
            client = get_client(settings)
            service, error = resolve(client, str(args.get("accessory") or ""))
            if error:
                return _ok(error)
            writable = {
                c.get("type"): c for c in service.get("serviceCharacteristics") or [] if c.get("canWrite")
            }
            if characteristic not in writable:
                match = [t for t in writable if t and t.lower() == characteristic.lower()]
                if match:
                    characteristic = match[0]
                else:
                    return _ok({
                        "error": f"{service.get('serviceName')} has no writable '{characteristic}'.",
                        "writable": sorted(
                            t for t, c in writable.items() if t and not _internal(t, c.get("format"))
                        ),
                    })
            if _is_unsecure(characteristic, value) and not settings.allow_unsecure:
                return _ok({
                    "error": f"Refused: setting {characteristic} to {value!r} would unlock, open or disarm "
                             f"'{service.get('serviceName')}'. This plugin blocks that by default. The user "
                             "can allow it with: hermes config set "
                             "plugins.entries.hermes-homebridge.settings.allow_unsecure_actions true",
                    "blocked": True,
                })
            fmt = writable[characteristic].get("format")
            before = _norm(fmt, (service.get("values") or {}).get(characteristic))
            updated = client.set_characteristic(service["uniqueId"], characteristic, value)
            after = None
            if isinstance(updated, dict):
                after = (updated.get("values") or {}).get(characteristic)
                if after is None:
                    for c in updated.get("serviceCharacteristics") or []:
                        if c.get("type") == characteristic:
                            after = c.get("value")
                after = _norm(fmt, after)
            return _ok({
                "success": True,
                "accessory": service.get("serviceName"),
                "id": service.get("uniqueId"),
                "characteristic": characteristic,
                "requested": _norm(fmt, value),
                "note": "before/now are Homebridge's view of the device, as current as the "
                        "device plugin's own status updates.",
                "before": before,
                "now": after,
                "values": _values(updated) if isinstance(updated, dict) else None,
                **({"fault": True, "fault_note": FAULT_NOTE}
                   if has_fault(updated if isinstance(updated, dict) else service) else {}),
            })
        except HomebridgeError as exc:
            return _err(exc)
        except Exception as exc:
            logger.exception("hb_set failed")
            return _err(exc)

    return {
        "hb_list_accessories": list_accessories,
        "hb_get_accessory": get_accessory,
        "hb_set": set_characteristic,
    }


# ------------------------------------------------------------------ /homebridge


def _fmt_value(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def slash_command(settings: Settings, raw_args: str) -> str:
    """/homebridge         -> every accessory, one line each, grouped by room if there are rooms
    /homebridge <name>  -> accessories whose name, type or room matches
    """
    if not is_configured(settings):
        return (
            "Homebridge is not configured. Add HOMEBRIDGE_USERNAME and HOMEBRIDGE_PASSWORD "
            "to ~/.hermes/.env (or, for a UI without authentication, only set "
            "plugins.entries.hermes-homebridge.settings.url), then try again."
        )
    query = (raw_args or "").strip()
    try:
        client = get_client(settings)
        services = _visible(client.list_services())
    except HomebridgeError as exc:
        return f"Homebridge: {exc}"
    rooms = _load_layout(client, services)
    if query:
        services = [s for s in services if _matches(s, query)]
    if not services:
        return f"No accessories match '{query}'." if query else "Homebridge returned no accessories."
    order = {r: i for i, r in enumerate(rooms)}
    lines = []
    current_room = None
    for s in sorted(services, key=lambda s: (
        order.get(s.get(ROOM_KEY), -1), str(s.get("humanType")), str(s.get("serviceName"))
    )):
        if rooms and s.get(ROOM_KEY) != current_room:
            current_room = s.get(ROOM_KEY)
            lines.append(f"{current_room}:")
        vals = ", ".join(f"{k} {_fmt_value(v)}" for k, v in _values(s).items())
        aliases = other_names(s)
        also = f" [also: {', '.join(aliases)}]" if aliases else ""
        fault = " [fault, values may be stale]" if has_fault(s) else ""
        lines.append(
            f"- {s.get('serviceName')} ({s.get('humanType')}){also}{fault}: "
            f"{vals or 'no readable state'}"
        )
    count = len(services)
    head = f"Homebridge at {settings.url}, {count} {'accessory' if count == 1 else 'accessories'}"
    return head + ("" if not query else f" matching '{query}'") + "\n" + "\n".join(lines)
