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
from .accessory_filter import ALLOW, DENY, NO_ROOMS, READ_ONLY, AccessoryFilter
from .client import HomebridgeClient, HomebridgeError
from .settings import CONFIG_PATH, list_hint

logger = logging.getLogger(__name__)

_UNIQUE_ID = re.compile(r"^[0-9a-f]{64}$")


# loadAccessories() in the UI's accessories.service.ts answers [] when it could not load anything.
# hap-client logs most of the reasons at debug level only, so the log is no more than a maybe.
# After six failed reads in a row it also forgets the bridge (getAccessories()). It does not search
# again by itself, but it does when the UI's Accessories page is opened (refreshInstances()).
NOTHING_RETURNED = (
    "The Homebridge UI returned no accessories at all. Homebridge may be stopped, restarting or "
    "unreachable from the UI. Check in the Homebridge UI that Homebridge is running, and open its "
    "Accessories page, which makes the UI search for it again. Then try again. Its log may show why."
)


def layout_needed(exc: Exception) -> str:
    return (
        f"The accessory filter has room: or name patterns, which can match a room or a name "
        f"set in the Homebridge UI, and the UI layout could not be read ({exc}). Nothing is "
        f"shown or changed until it can be read, so no accessory slips through. Try again, or "
        f"use type: patterns or accessory ids in {CONFIG_PATH}.{DENY}, {ALLOW} and {READ_ONLY}."
    )


class ToolError(Exception):
    """An expected problem with what the agent asked for. ``payload`` is the tool's answer."""

    def __init__(self, payload: dict):
        super().__init__(payload.get("error", ""))
        self.payload = payload


class NothingReturned(ToolError):
    """The UI's accessory list is empty, which says nothing about the names asked for."""

    def __init__(self):
        super().__init__({"error": NOTHING_RETURNED})


def apply_layout(layout: Any, accessories: list[Accessory]) -> list[str]:
    """Set the room and UI name on each accessory; return the room names in layout order.

    Rooms and customName come from the UI layout (GET /api/accessories/layout). The UI keeps
    one layout per UI user, so these are the ones of the user Hermes logs in as.

    Any rename in the UI saves a layout, so one default room holding everything is not a
    room setup. Rooms count once there are two or more; then accessories that are not placed
    anywhere sit in the default room, as in the UI. Otherwise this returns [] and sets no
    rooms.

    Each layout entry goes to one accessory at most, as in the UI's findInLayout(). There the
    first match in list order gets it. The order here is our own: entries with an accessory's
    current id first, then entries with its old id, then the rest. So a look-alike cannot take the
    room of the accessory that was put there. Nor can an entry from before the UI upgrade, which
    the UI may keep after the accessory was placed again (mergeWithUndiscoveredServices()).
    """
    rooms = [r for r in layout or [] if isinstance(r, dict) and r.get("name")]
    has_rooms = len(rooms) > 1 and any(r.get("services") for r in rooms)
    default = next((r for r in rooms if r.get("isDefault")), rooms[0] if rooms else None)
    entries = [(r, e) for r in rooms for e in r.get("services") or [] if isinstance(e, dict)]
    name_ids = [e.get("nameBasedUniqueId") for _, e in entries]
    free = [(r, e) for r, e in entries if e.get("name")]
    unplaced = accessories
    for fits in (lambda a, uid: uid == a.id, Accessory.has_id, lambda a, uid: True):
        waiting, unplaced = unplaced, []
        for acc in waiting:
            i = next(
                (i for i, (_, e) in enumerate(free)
                 if fits(acc, e.get("uniqueId")) and acc.is_layout_entry(e, name_ids)),
                None,
            )
            if i is None:
                unplaced.append(acc)
                continue
            room, entry = free.pop(i)
            if str(entry.get("customName") or "").strip():
                acc.ui_name = str(entry["customName"]).strip()
            if has_rooms:
                acc.room = str(room["name"])
    if has_rooms:
        for acc in unplaced:
            acc.room = str(default["name"])
    return [str(r["name"]) for r in rooms] if has_rooms else []


class Home:
    def __init__(self, client: HomebridgeClient, accessory_filter: AccessoryFilter):
        self.client = client
        self.filter = accessory_filter
        self._all: Optional[list[Accessory]] = None
        self._accessories: Optional[list[Accessory]] = None
        self._hidden: list[Accessory] = []
        self._rooms: Optional[list[str]] = None  # None until the layout was asked for

    def _everything(self) -> list[Accessory]:
        """Every accessory the UI shows, hidden ones included. One list request per Home.
        Raises NothingReturned when the UI's list is empty.

        When a filter pattern can match on a room or a UI name, the layout is read first, so
        the filter sees what the tools will show. Without the layout such a pattern could let
        through an accessory it should hide or protect, so then the call fails instead. A
        layout of the wrong JSON shape is a HomebridgeError too (``get_layout``). An entry that
        fits nothing in this home can stop the call as well (``AccessoryFilter.check``).
        """
        if self._all is None:
            services = self.client.list_services()
            if not services:
                raise NothingReturned()
            accessories = Accessory.visible(services)
            if self.filter.needs_layout:
                try:
                    self._rooms = apply_layout(self.client.get_layout(), accessories)
                except HomebridgeError as exc:
                    raise ToolError({"error": layout_needed(exc)})
                self.filter.check(accessories, self._rooms)
            self._all = accessories
        return self._all

    def _apply_filter(self) -> None:
        """Split every accessory into visible and hidden, and mark the read-only ones."""
        if self._accessories is not None:
            return
        self._accessories, self._hidden = [], []
        for acc in self._everything():
            if self.filter.hidden(acc):
                self._hidden.append(acc)
            else:
                verdict = self.filter.read_only(acc)
                acc.read_only_pattern = verdict.pattern if verdict else None
                self._accessories.append(acc)

    @property
    def accessories(self) -> list[Accessory]:
        """Every accessory the tools may see: the accessory filter's hidden ones left out."""
        self._apply_filter()
        return self._accessories

    @property
    def hidden(self) -> list[Accessory]:
        """The accessories the accessory filter hides. Only for counting and refusing."""
        self._apply_filter()
        return self._hidden

    def rooms(self) -> list[str]:
        """Room names in layout order, [] when no rooms are set up. Rooms and UI names are
        extras: when the layout cannot be read, this is [] and everything else still works
        (unless an accessory filter pattern needs the layout, see ``_everything``)."""
        accessories = self._everything()
        if self._rooms is None:
            try:
                self._rooms = apply_layout(self.client.get_layout(), accessories)
            except HomebridgeError as exc:
                logger.debug("hermes-homebridge: no layout: %s", exc)
                self._rooms = []
        return self._rooms

    def find(self, accessory: str) -> Accessory:
        """One accessory by id or name. Raises ToolError when there is none, or several.

        A name is looked up in this order: exact among the visible, exact among the hidden
        (refused), words among the visible, words among the hidden (refused). So the exact name of
        a hidden accessory never picks another one. When the layout cannot be read, UI names are
        unknown and a hidden accessory is not recognised by its UI name."""
        accessory = (accessory or "").strip()
        if not accessory:
            raise ToolError({"error": "No accessory given. Pass its id or name."})
        if _UNIQUE_ID.match(accessory.lower()):
            uid = accessory.lower()
            found = next((a for a in self.accessories if a.has_id(uid)), None)
            if found:
                return found
            shared = [a for a in self.accessories if a.old_id == uid]
            if shared:
                self.rooms()  # candidates show their room
                raise ToolError({
                    "error": f"{accessory} is an old id that several accessories had. Ask which one "
                             f"is meant, then use its id.",
                    "candidates": [a.row() for a in shared],
                })
            self._refuse_hidden(accessory, [a for a in self.hidden if uid in (a.id, a.old_id)])
            raise ToolError({"error": f"No accessory with id {accessory}."})
        wanted = accessory.lower()

        def exact(among: list[Accessory]) -> list[Accessory]:
            return [a for a in among if wanted in (n.lower() for n in a.names())]

        def by_words(among: list[Accessory]) -> list[Accessory]:
            return [a for a in among if a.matches(accessory)]

        candidates = exact(self.accessories)
        if len(candidates) == 1:
            return candidates[0]
        # Only now is the layout worth a request: a UI name, "office lamp", or candidates that
        # show their room.
        self.rooms()
        candidates = exact(self.accessories)
        if not candidates:
            self._refuse_hidden(accessory, exact(self.hidden))
            candidates = by_words(self.accessories)
        if len(candidates) == 1:
            return candidates[0]
        if not candidates:
            self._refuse_hidden(accessory, by_words(self.hidden))
            raise ToolError({
                "error": f"No accessory matches '{accessory}'. Call hb_list_accessories to see the names."
            })
        raise ToolError({
            "error": f"'{accessory}' matches {len(candidates)} accessories. Use one of these ids.",
            "candidates": [a.row() for a in candidates[:20]],
        })

    def _refuse_hidden(self, asked: str, hidden: list[Accessory]) -> None:
        """Raise the filter's refusal when what was asked for matches only hidden accessories,
        so the agent stops instead of looking for it under other names."""
        if not hidden:
            return
        reasons, settings = [], set()
        for acc in hidden[:5]:
            verdict = self.filter.hidden(acc)
            settings.add(verdict.setting)
            if verdict.pattern is not None:
                reasons.append(f"'{acc.name}' matches '{verdict.pattern}' in {verdict.setting}")
            else:
                reasons.append(f"'{acc.name}' is not on {verdict.setting}")
        raise ToolError({
            "error": f"'{asked}' is excluded by the accessory filter: {'; '.join(reasons)}. This is "
                     f"the user's setting, not a fault. Do not look for it under another name. "
                     f"The user can change it by setting the whole list again: "
                     + " or ".join(list_hint(s) for s in sorted(settings)),
        })

    def select(self, room: str = "", query: str = "") -> list[Accessory]:
        """Accessories in a room and/or matching a query, sorted by room (layout order), type
        and name. Raises ToolError for a room that does not exist.

        TV inputs are folded into their Television, as on the UI's Accessories page. An Input
        Source is left out while a Television on the same accessory is among ``accessories``,
        whatever its room. The UI never puts an input in a room (homebridge-config-ui-x 5.29,
        ui/src/app/core/accessories/accessories.service.ts, hiddenTypes and sortIntoRooms()).
        ``find`` still finds it."""
        rooms = self.rooms()
        tvs = [a for a in self.accessories if a.hap_type == "Television"]
        found = [a for a in self.accessories if not any(a.is_input_of(tv) for tv in tvs)]
        room = (room or "").strip()
        if room:
            if not rooms:
                raise ToolError({"error": f"{NO_ROOMS} Until then, filter with query instead."})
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
