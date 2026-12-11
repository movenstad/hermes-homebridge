"""The home as one tool call sees it: the accessories, their rooms and UI names.

A ``Home`` reads the accessory list at most once and the UI layout at most once, and answers
the two questions every tool asks: "which accessory is this?" (``find``) and "which
accessories are these?" (``select``). Listing, reading and switching all pick accessories
here, so a name or a room means the same thing in each of them.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from .accessory import Accessory
from .client import HomebridgeClient, HomebridgeError

logger = logging.getLogger(__name__)

_UNIQUE_ID = re.compile(r"^[0-9a-f]{64}$")

NO_ROOMS = (
    "No rooms are set up for the Homebridge user Hermes logs in as. Rooms come from the "
    "Homebridge UI Accessories page and are kept per UI user: log in to the UI as that user "
    "and drag the accessories into rooms. Until then, filter with query instead."
)


class ToolError(Exception):
    """An expected problem with what the agent asked for. ``payload`` is the tool's answer."""

    def __init__(self, payload: dict):
        super().__init__(payload.get("error", ""))
        self.payload = payload


def apply_layout(layout: Any, accessories: list[Accessory]) -> list[str]:
    """Set the room and UI name on each accessory; return the room names in layout order.

    Rooms and customName come from the UI layout (GET /api/accessories/layout). The UI keeps
    one layout per UI user, so these are the ones of the user Hermes logs in as.

    Any rename in the UI saves a layout, so one default room holding everything is not a
    room setup. Rooms count once there are two or more; then accessories that are not placed
    anywhere sit in the default room, as in the UI. Otherwise this returns [] and sets no
    rooms.
    """
    rooms = [r for r in layout or [] if isinstance(r, dict) and r.get("name")]
    has_rooms = len(rooms) > 1 and any(r.get("services") for r in rooms)
    default = next((r for r in rooms if r.get("isDefault")), rooms[0] if rooms else None)
    for acc in accessories:
        room, entry = default, None
        for r in rooms:
            entry = next(
                (e for e in r.get("services") or []
                 if isinstance(e, dict) and e.get("name") and acc.is_layout_entry(e)),
                None,
            )
            if entry:
                room = r
                break
        if entry and str(entry.get("customName") or "").strip():
            acc.ui_name = str(entry["customName"]).strip()
        if has_rooms and room:
            acc.room = str(room["name"])
    return [str(r["name"]) for r in rooms] if has_rooms else []


class Home:
    def __init__(self, client: HomebridgeClient):
        self.client = client
        self._accessories: Optional[list[Accessory]] = None
        self._rooms: Optional[list[str]] = None  # None until the layout was asked for

    @property
    def accessories(self) -> list[Accessory]:
        """Every visible accessory. One list request per Home."""
        if self._accessories is None:
            self._accessories = Accessory.visible(self.client.list_services())
        return self._accessories

    def rooms(self) -> list[str]:
        """Room names in layout order, [] when no rooms are set up. Rooms and UI names are
        extras: when the layout cannot be read, this is [] and everything else still works."""
        if self._rooms is None:
            accessories = self.accessories
            try:
                self._rooms = apply_layout(self.client.get_layout(), accessories)
            except HomebridgeError as exc:
                logger.debug("hermes-homebridge: no layout: %s", exc)
                self._rooms = []
        return self._rooms

    def find(self, accessory: str) -> Accessory:
        """One accessory by id or name. Raises ToolError when there is none, or several."""
        accessory = (accessory or "").strip()
        if not accessory:
            raise ToolError({"error": "No accessory given. Pass its id or name."})
        if _UNIQUE_ID.match(accessory.lower()):
            found = next((a for a in self.accessories if a.id == accessory.lower()), None)
            if found:
                return found
            raise ToolError({"error": f"No accessory with id {accessory}."})
        wanted = accessory.lower()

        def exact() -> list[Accessory]:
            return [a for a in self.accessories if wanted in (n.lower() for n in a.names())]

        candidates = exact()
        if len(candidates) == 1:
            return candidates[0]
        # Only now is the layout worth a request: a UI name, "office lamp", or candidates that
        # show their room.
        self.rooms()
        candidates = exact() or [a for a in self.accessories if a.matches(accessory)]
        if len(candidates) == 1:
            return candidates[0]
        if not candidates:
            raise ToolError({
                "error": f"No accessory matches '{accessory}'. Call hb_list_accessories to see the names."
            })
        raise ToolError({
            "error": f"'{accessory}' matches {len(candidates)} accessories. Use one of these ids.",
            "candidates": [a.row() for a in candidates[:20]],
        })

    def select(self, room: str = "", query: str = "") -> list[Accessory]:
        """Accessories in a room and/or matching a query, sorted by room (layout order), type
        and name. Raises ToolError for a room that does not exist."""
        rooms = self.rooms()
        found = self.accessories
        room = (room or "").strip()
        if room:
            if not rooms:
                raise ToolError({"error": NO_ROOMS})
            if not any(r.lower() == room.lower() for r in rooms):
                raise ToolError({"error": f"No room called '{room}'.", "rooms": rooms})
            found = [a for a in found if a.room.lower() == room.lower()]
        query = (query or "").strip()
        if query:
            found = [a for a in found if a.matches(query)]
        order = {r: i for i, r in enumerate(rooms)}
        return sorted(found, key=lambda a: (order.get(a.room, -1), a.type, a.name))

    def read(self, acc: Accessory) -> Accessory:
        """A fresh read of one accessory (the UI refreshes its characteristics first), with
        room and UI name."""
        self.rooms()
        return acc.refreshed(self.client.get_service(acc.id))
