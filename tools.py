"""Tool handlers and the /homebridge command.

Each handler picks accessories through a ``Home``, writes through ``write()`` (one change) or
``write_batch()`` (several, each through ``write()``), and turns the
result into the JSON string the agent reads. Errors take one path: ``_tool`` turns every
exception into ``{"error": ...}``, so nothing raises into the agent loop.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

from .accessory_filter import ALLOW, DENY, AccessoryFilter
from .batch import write_batch
from .client import HomebridgeError, connect
from .home import NO_ROOMS, Home, ToolError
from .settings import CONFIG_PATH, Settings, SettingsError, is_configured
from .write import write

logger = logging.getLogger(__name__)

EMPTY_NOTE = (
    "Homebridge returned no accessories. Accessory control needs Homebridge in insecure mode "
    "(Homebridge UI > Settings)."
)

FILTERED_NOTE = (
    "The accessory filter hides all {count} accessories, so there is nothing to show. This is "
    "the user's setting, not a Homebridge problem. They are chosen with {path}.{deny} and {allow}."
)


def _tool(name: str, fn: Callable[[dict], dict]) -> Callable[..., str]:
    """Wrap a handler body: dict in, JSON string out, never an exception."""

    def handler(args: dict, **kwargs) -> str:
        try:
            payload = fn(args or {})
        except ToolError as exc:
            payload = exc.payload
        except (HomebridgeError, SettingsError) as exc:
            payload = {"error": str(exc)}
        except Exception as exc:  # never raise into the agent loop
            logger.exception("%s failed", name)
            payload = {"error": str(exc)}
        return json.dumps(payload, ensure_ascii=False, default=str)

    return handler


def _arg(args: dict, key: str) -> str:
    return str(args.get(key) or "").strip()


def _home(settings: Settings) -> Home:
    """A Home for one call, with the accessory filter as the settings say right now."""
    return Home(connect(settings), AccessoryFilter.from_settings(settings))


def _all_hidden_note(h: Home) -> str:
    note = FILTERED_NOTE.format(count=len(h.hidden), path=CONFIG_PATH, deny=DENY, allow=ALLOW)
    if h.filter.needs_rooms and not h.rooms():
        note += " The filter has room: patterns, and with no rooms set up they match nothing. " + NO_ROOMS
    return note


def make_handlers(settings: Settings) -> dict[str, Callable[..., str]]:
    def list_accessories(args: dict) -> dict:
        h = _home(settings)
        query, room = _arg(args, "query"), _arg(args, "room")
        rows = [a.row() for a in h.select(room=room, query=query)]
        if not rows and not query and not room and not h.hidden:
            return {"count": 0, "accessories": [], "note": EMPTY_NOTE}
        out: dict[str, Any] = {"count": len(rows), "accessories": rows}
        if h.hidden:
            out["hidden_by_filter"] = len(h.hidden)
            if not h.accessories:
                out["note"] = _all_hidden_note(h)
        if h.rooms():
            out["rooms"] = h.rooms()
        return out

    def get_accessory(args: dict) -> dict:
        h = _home(settings)
        acc = h.find(_arg(args, "accessory"))
        out = h.read(acc).detail()
        out.update(acc.tv_parts(h.accessories))
        return out

    def set_characteristic(args: dict) -> dict:
        characteristic = _arg(args, "characteristic")
        if not characteristic:
            return {"error": "No characteristic given (for example On, Brightness, TargetTemperature)."}
        if "value" not in args:
            return {"error": "No value given."}
        h = _home(settings)
        acc = h.find(_arg(args, "accessory"))
        return write(h.client, acc, characteristic, args["value"], allow_unsecure=settings.allow_unsecure)

    def set_many(args: dict) -> dict:
        return write_batch(_home(settings), args.get("changes"), allow_unsecure=settings.allow_unsecure)

    return {
        "hb_list_accessories": _tool("hb_list_accessories", list_accessories),
        "hb_get_accessory": _tool("hb_get_accessory", get_accessory),
        "hb_set": _tool("hb_set", set_characteristic),
        "hb_set_many": _tool("hb_set_many", set_many),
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
    query = (raw_args or "").strip()
    try:
        if not is_configured(settings):  # raises when Hermes cannot read the secrets
            return (
                "Homebridge is not configured. Add HOMEBRIDGE_USERNAME and HOMEBRIDGE_PASSWORD "
                "to ~/.hermes/.env (or, for a UI without authentication, only set "
                f"{CONFIG_PATH}.url), then try again."
            )
        return _listing(settings, query)
    except (HomebridgeError, SettingsError, ToolError) as exc:
        return f"Homebridge: {exc}"
    except Exception as exc:  # never raise into the agent loop
        logger.exception("/homebridge failed")
        return f"Homebridge: {exc}"


def _listing(settings: Settings, query: str) -> str:
    h = _home(settings)
    found = h.select(query=query)
    rooms = h.rooms()
    if not found:
        if query:
            return f"No accessories match '{query}'."
        return _all_hidden_note(h) if h.hidden else "Homebridge returned no accessories."
    lines = []
    current_room = None
    for a in found:
        if rooms and a.room != current_room:
            current_room = a.room
            lines.append(f"{current_room}:")
        vals = ", ".join(f"{k} {_fmt_value(v)}" for k, v in a.state().items())
        aliases = a.other_names()
        also = f" [also: {', '.join(aliases)}]" if aliases else ""
        read_only = " [read-only]" if a.read_only else ""
        fault = " [fault, values may be stale]" if a.fault else ""
        lines.append(f"- {a.name} ({a.type}){also}{read_only}{fault}: {vals or 'no readable state'}")
    count = len(found)
    head = f"Homebridge at {settings.url}, {count} {'accessory' if count == 1 else 'accessories'}"
    return head + ("" if not query else f" matching '{query}'") + "\n" + "\n".join(lines)
