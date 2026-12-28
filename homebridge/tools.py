"""The tools, the /homebridge command and the skill, declared on ``plugin`` with the Hermes SDK.

A tool's docstring and field descriptions are the text the model sees. Hermes checks the arguments
against the signature and refuses what does not fit before the tool runs.

Each tool picks accessories through a ``Home`` and writes through ``write()`` (one change) or
``write_batch()`` (several, each through ``write()``). Before a tool that writes, Hermes asks the
user: ``pin_accessories()`` and ``ask_first()`` say what (``approval.py``). Errors take one path:
``_error`` turns every exception into ``{"error": ...}``, so nothing raises into the agent loop.
"""

from __future__ import annotations

import json
import logging
from functools import wraps
from typing import Annotated, Any, Callable

from hermes_sdk import CommandContext, HookContext, Plugin, Services, ToolCall, ToolParams
from hermes_sdk import tool as tool_events
from hermes_sdk.hooks import ModifyArgs, RequestApproval, ToolBlock, ToolProposed
from pydantic import Field

from .accessory_filter import ALLOW, DENY, NO_ROOMS, AccessoryFilter
from .approval import WRITING_TOOLS, decide, in_time, pinned, shown_refused
from .batch import MAX_CHANGES, resolve_one, write_batch
from .client import HomebridgeError, connect
from .home import Home, NothingReturned, ToolError
from .settings import CONFIG_PATH, ENV_HINT, Settings, SettingsError, is_configured
from .write import write

logger = logging.getLogger(__name__)

TOOLSET = "homebridge"

plugin = Plugin()
plugin.skill(
    "homebridge",
    "skills/homebridge/SKILL.md",
    "Use when controlling or scheduling Homebridge/HomeKit accessories. Characteristic names and values.",
)

NO_ACCESSORIES_NOTE = "Homebridge has no accessories to show."

FILTERED_NOTE = (
    "The accessory filter hides all {count} accessories, so there is nothing to show. This is "
    "the user's setting, not a Homebridge problem. They are chosen with {path}.{deny} and {allow}."
)


def _json(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _error(exc: Exception, where: str) -> dict:
    """The answer for a call that raised. Only problems nobody planned for are logged."""
    if isinstance(exc, ToolError):
        return exc.payload
    if not isinstance(exc, (HomebridgeError, SettingsError)):
        logger.error("%s failed", where, exc_info=exc)
    return {"error": str(exc)}


def _answer(fn: Callable[..., dict]) -> Callable[..., str]:
    """Wrap a tool body: a dict or any error goes out as a JSON string, never as an exception."""

    @wraps(fn)
    def tool(ctx: ToolCall, **args) -> str:
        try:
            return _json(fn(ctx, **args))
        except Exception as exc:  # never raise into the agent loop
            return _json(_error(exc, fn.__name__))

    return tool


def _configured(services: Services) -> bool:
    try:
        return is_configured(Settings(services))
    except Exception:  # must not raise; /homebridge shows the error itself
        return False


def _home(settings: Settings) -> Home:
    """A Home for one call, with the accessory filter as the settings say right now."""
    return Home(connect(settings), AccessoryFilter.from_settings(settings))


def _all_hidden_note(h: Home) -> str:
    note = FILTERED_NOTE.format(count=len(h.hidden), path=CONFIG_PATH, deny=DENY, allow=ALLOW)
    if h.filter.needs_rooms and not h.rooms():
        note += " The filter has room: patterns, and with no rooms set up they match nothing. " + NO_ROOMS
    return note


# ------------------------------------------------------------------ tools

Value = bool | int | float | str


class Change(ToolParams):
    """One change."""

    accessory: str = Field(description="Accessory id from hb_list_accessories, or any of its names.")
    characteristic: str = Field(description="HomeKit characteristic type, for example On, Brightness.")
    value: Value = Field(description="New value.")


@plugin.tool(toolset=TOOLSET, emoji="🏠", available=_configured)
@_answer
def hb_list_accessories(
    ctx: ToolCall,
    # None as well as text: models send null for an argument they leave out
    query: Annotated[str | None, Field(description=(
        "Optional filter on any name, type, room or bridge, case-insensitive, all words "
        "must match (for example 'office lights', 'lightbulb', 'temperature sensor')."
    ))] = None,
    room: Annotated[str | None, Field(description=(
        "Optional exact room name (case-insensitive) from the Homebridge UI layout. "
        "Only accessories in that room are listed."
    ))] = None,
) -> dict:
    """List the smart home accessories exposed by the user's Homebridge server (HomeKit
    accessories: lights, switches, outlets, sensors, thermostats, locks, fans, blinds).
    Each row has the accessory id, name (plus other_names: the Apple Home or Homebridge UI
    name, when those differ), type, room, current values (On, Brightness,
    CurrentTemperature, ...) and the characteristics that can be set. The answer lists the
    room names under 'rooms' when rooms are set up. 'fault': true means the device reports
    a fault (StatusFault, often unreachable) or a sensor reports it is not working
    (StatusActive false), so its values may be stale. 'read_only': true means the
    user allows reading it but never changing it. The user can hide accessories from
    Hermes; 'hidden_by_filter' counts them. TV inputs are folded into their Television and
    not listed as rows. hb_get_accessory on the Television lists them under 'inputs'. Use
    it to answer 'what is on', 'what is the temperature', 'which lights are on in the
    office', or to find the name or id before hb_set."""
    h = _home(Settings(ctx.services))
    try:
        rows = [a.row() for a in h.select(room=(room or "").strip(), query=(query or "").strip())]
    except NothingReturned as exc:
        return {"count": 0, "accessories": [], "note": str(exc)}
    out: dict[str, Any] = {"count": len(rows), "accessories": rows}
    if h.hidden:
        out["hidden_by_filter"] = len(h.hidden)
    if not h.accessories:
        out["note"] = _all_hidden_note(h) if h.hidden else NO_ACCESSORIES_NOTE
    if h.rooms():
        out["rooms"] = h.rooms()
    return out


@plugin.tool(toolset=TOOLSET, emoji="🏠", available=_configured)
@_answer
def hb_get_accessory(
    ctx: ToolCall,
    accessory: Annotated[str, Field(description="Accessory id from hb_list_accessories, or its name.")],
) -> dict:
    """Read one Homebridge accessory live from the device, with every characteristic, its
    current value, format, unit, min/max/step and valid values. Use it before setting an
    unfamiliar characteristic, or when a fresh reading matters. not_responding names the
    characteristics that did not answer (No Response in Apple Home), so their values are
    not current. Listings cannot show this. For a Television it also
    lists its inputs (identifier and name, for ActiveIdentifier) and its speaker."""
    h = _home(Settings(ctx.services))
    acc = h.find(accessory.strip())
    out = h.read(acc).detail()
    out.update(acc.tv_parts(h.accessories))
    return out


@plugin.tool(toolset=TOOLSET, emoji="💡", available=_configured)
@_answer
def hb_set(
    ctx: ToolCall,
    accessory: Annotated[str, Field(description=(
        "Accessory id from hb_list_accessories, or any of its names (name or "
        "other_names). A room word can narrow a name ('office lamp')."
    ))],
    characteristic: Annotated[str, Field(description=(
        "HomeKit characteristic type, for example On, Brightness, TargetTemperature."
    ))],
    value: Annotated[Value, Field(description=(
        "New value. Booleans for On, numbers for levels and states. Must fit the "
        "characteristic's format, min, max, step and valid values."
    ))],
) -> dict:
    """Control a Homebridge accessory by setting one HomeKit characteristic. Examples:
    On=true/false (lights, switches, outlets, fans), Brightness=0-100, Hue=0-360,
    Saturation=0-100, ColorTemperature=140-500 (mired), TargetTemperature (always
    celsius, convert from fahrenheit), TargetHeatingCoolingState 0 off/1 heat/2 cool/3 auto,
    TargetPosition=0-100 (blinds, doors, windows; 0 closed), RotationSpeed=0-100,
    Active 0/1 (power for fans, purifiers, heater coolers, TVs; opens valves),
    ActiveIdentifier (TV input), RemoteKey, Mute/VolumeSelector (TV speaker), LockTargetState
    1 lock/0 unlock, TargetDoorState 1 close/0 open. Call once per characteristic; for
    several changes at once (a room's lights) use hb_set_many. Unlocking, opening doors,
    garage doors or windows, and disarming alarms are blocked unless the user allowed them.
    Read-only accessories are always blocked. Hermes itself asks the user to approve
    changes, so do not ask in the chat too. If the user says no or does not answer, stop.
    error means the change was refused or never sent. unconfirmed: true means it may have
    been sent and no clear answer came back, or the device refused it or did not respond.
    The accessory may have changed: read it before sending it again. differs: true means the
    read-back does not show the requested value, so do not report the change as done.
    not_responding names characteristics that did not answer, so their values are not current."""
    settings = Settings(ctx.services)
    h = _home(settings)
    change = resolve_one(h, {"accessory": accessory, "characteristic": characteristic, "value": value})
    return write(h.client, *change, allow_unsecure=settings.allow_unsecure)


@plugin.tool(toolset=TOOLSET, emoji="💡", available=_configured)
@_answer
def hb_set_many(
    ctx: ToolCall,
    changes: Annotated[list[Change], Field(
        min_length=1, max_length=MAX_CHANGES, description="The changes, run in this order."
    )],
) -> dict:
    """Make several changes in one call, for example turn off every light in a room. Find the
    accessories with hb_list_accessories first (room or query) and name each one here;
    this tool does not pick accessories by room. Characteristics and values are the same
    as for hb_set. Hermes asks the user once for the whole list, so prefer one call here over
    several hb_set calls. If any name matches nothing or several accessories, nothing is written
    and the problems come back. Otherwise the changes run in order, each with its own
    result: status done, failed (refused or never sent, or fault: true when the device
    reports a fault after the write), unconfirmed (it may have been sent, but no clear
    answer came back, or the device refused it or did not respond, so the accessory may have
    changed; read it before sending it again), blocked (unlock/open/disarm not allowed, or
    read_only: true for an accessory the user made read-only), skipped_fault
    (the device reports a fault, so no write was sent) or not_started (time ran out; send
    those again). differs: true means the read-back does not show the requested value,
    so do not report that change as done. not_responding names characteristics that did not
    answer, so their values are not current.
    At most 20 changes per call."""
    settings = Settings(ctx.services)
    changes = [c.model_dump() for c in changes]
    return write_batch(
        _home(settings), changes, allow_unsecure=settings.allow_unsecure, refused=shown_refused(changes)
    )


# ------------------------------------------------------------------ approval
#
# Hermes calls these two for every tool call it makes, so they look at the tool name first. One that
# raises or takes too long blocks tools that have nothing to do with Homebridge.


@plugin.on(tool_events.edit_args)
def pin_accessories(ctx: HookContext, event: ToolProposed) -> ModifyArgs | None:
    """Put accessory ids in place of names. The arguments are not checked yet here."""
    if event.tool_name not in WRITING_TOOLS:
        return None
    try:
        return in_time(
            lambda: ModifyArgs(pinned(_home(Settings(ctx.services)), event.tool_name, event.args))
        )
    except Exception as exc:  # ask_first() meets the same problem and refuses the call
        logger.debug("No accessory ids for %s: %s", event.tool_name, exc)
        return None


@plugin.on(tool_events.before_call)
def ask_first(ctx: HookContext, event: ToolProposed) -> ToolBlock | RequestApproval | None:
    """Have the user approve every write, or refuse it unasked with the answer the tool would give."""
    if event.tool_name not in WRITING_TOOLS:
        return None

    def look() -> RequestApproval:
        settings = Settings(ctx.services)
        return decide(_home(settings), event.tool_name, event.args, allow_unsecure=settings.allow_unsecure)

    try:
        return in_time(look)
    except Exception as exc:
        return ToolBlock(_json(_error(exc, f"The approval of {event.tool_name}")))


# ------------------------------------------------------------------ /homebridge


def _fmt_value(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


@plugin.command("homebridge", "Show Homebridge accessories and their state", args_hint="[name filter]")
def slash_command(ctx: CommandContext, raw_args: str) -> str:
    """/homebridge         -> every accessory, one line each, grouped by room if there are rooms
    /homebridge <name>  -> accessories whose name, type or room matches
    """
    settings = Settings(ctx.services)
    query = (raw_args or "").strip()
    try:
        if not is_configured(settings):  # raises when Hermes cannot read the secrets
            return (
                "Homebridge is not configured. Set HOMEBRIDGE_USERNAME and HOMEBRIDGE_PASSWORD "
                f"{ENV_HINT} For a UI without authentication, only set {CONFIG_PATH}.url. "
                "Then try again."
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
        return _all_hidden_note(h) if h.hidden else NO_ACCESSORIES_NOTE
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
