"""The approval: Hermes asks the user before a tool call that writes.

Hermes asks the plugin twice before a tool runs (the two subscriptions in ``tools.py``).
``pinned()`` puts the accessory's current id in place of its name, so the card and the write mean
the same accessory. ``decide()`` finds the accessories again in the final arguments, which another
plugin may have edited, and says what the user is asked. Hermes shows the card, waits, keeps
"session" and "always" answers and refuses when nobody can answer. Nothing here writes.

A call that needs no card raises ``ToolError`` with the tool's own answer, and must then be
blocked. Letting it through would let the tool look the name up again and write unasked.
"""

from __future__ import annotations

import hashlib
import html
import json
import unicodedata
from concurrent.futures import Future
from contextvars import copy_context
from itertools import groupby
from threading import Thread
from typing import Any, Callable, Mapping

from hermes_sdk.hooks import RequestApproval

from .accessory import Accessory
from .batch import resolve, resolve_one, write_batch
from .client import HomebridgeError
from .home import Home, ToolError
from .write import describe, is_unsecure, refusal

WRITING_TOOLS = {"hb_set", "hb_set_many"}

# After 30 seconds in a plugin's hook, the default of plugins.hook_callback_timeout, Hermes blocks
# every tool call, not only this plugin's, for a minute (hermes_cli/plugins_dispatch.py).
# timeout_seconds does not prevent that: it counts per request, and a lookup can log in, list and
# read the layout.
LOOKUP_SECONDS = 20.0

# Discord cuts the text of a card here, Slack and Telegram at 500 (_EA_REASON_BUDGET in their
# adapters). The plugin is not told where the card goes.
MAX_CARD = 300
# Characters that show as nothing. Hermes shows them, and all of Unicode's category C, as an escape
# (_APPROVAL_BLANK_GLYPHS in agent/redact_approval_display.py).
_BLANK = "\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0" + "".join(
    map(chr, [*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0)])
)

# The refusals the last card of a batch showed, by index, for each batch that had any. A setting or a
# limit can change while the card is open, and the user did not approve those changes.
# shortcut: kept until the plugin is loaded again, a few lines per batch. Expire them if it adds up.
_shown_refused: dict[str, dict[int, dict]] = {}


def in_time(look: Callable[[], Any]) -> Any:
    """``look()`` in a thread of its own, given up after ``LOOKUP_SECONDS``."""
    future: Future = Future()

    def run() -> None:
        try:
            future.set_result(look())
        except BaseException as exc:
            future.set_exception(exc)

    # in the caller's context, where Hermes keeps the active profile and its secrets
    Thread(target=copy_context().run, args=(run,), name="homebridge-approval", daemon=True).start()
    try:
        return future.result(LOOKUP_SECONDS)
    except TimeoutError:
        raise HomebridgeError(
            f"Nothing was written: Homebridge took longer than {LOOKUP_SECONDS:g} seconds to answer, "
            f"so the user could not be asked. Try again later."
        ) from None


def _changes(tool: str, args: Mapping[str, Any]) -> list[dict]:
    return args["changes"] if tool == "hb_set_many" else [dict(args)]


def _batch_key(changes: list[dict]) -> str:
    return json.dumps(changes, sort_keys=True)


def shown_refused(changes: list[dict]) -> dict[int, dict]:
    """The changes of this batch that the user was told will be refused: index and refusal."""
    return _shown_refused.get(_batch_key(changes), {})


def pinned(home: Home, tool: str, args: Mapping[str, Any]) -> dict:
    """The arguments to replace, so that they name every accessory by its current id."""
    changes = _changes(tool, args)
    ids = [acc.id for acc, _, _ in resolve(home, changes)]
    if tool == "hb_set_many":
        return {"changes": [{**change, "accessory": uid} for change, uid in zip(changes, ids)]}
    return {"accessory": ids[0]}


def decide(home: Home, tool: str, args: Mapping[str, Any], *, allow_unsecure: bool) -> RequestApproval:
    """What to ask the user about this call. Raises ToolError when it must be refused unasked."""
    changes = _changes(tool, args)
    single = tool == "hb_set"
    resolved = [resolve_one(home, changes[0])] if single else resolve(home, changes)
    unpinned = [
        {"given": change["accessory"], "id": acc.id}
        for change, (acc, _, _) in zip(changes, resolved) if change["accessory"] != acc.id
    ]
    if unpinned:
        raise ToolError({
            "error": "Nothing was written. The user is only asked about accessories given by their "
                     "current id, since a name could mean another accessory by the time of the write. "
                     "Send the call again with these ids.",
            "accessories": unpinned,
        })
    refusals = [refusal(*change, allow_unsecure=allow_unsecure) for change in resolved]
    if single and refusals[0]:
        raise ToolError(refusals[0])
    if not single and all(refused or acc.fault for refused, (acc, _, _) in zip(refusals, resolved)):
        # refused, or skipped for a fault: the batch sends nothing and only gives its answer
        raise ToolError(write_batch(home, changes, allow_unsecure=allow_unsecure))

    home.rooms()  # the card tells accessories apart by UI name and room
    lines, covers = [], []
    for (acc, characteristic, value), refused in zip(resolved, refusals):
        change = describe(acc, characteristic, value)
        name, value = change["characteristic"], change["requested"]
        if isinstance(value, float) and value.is_integer():
            value = int(value)  # 21.0 and 21 are the same change
        what = "Will be refused, set" if refused else (
            "Unlock, open or disarm, set" if is_unsecure(acc.hap_type, name, value) else "Set")
        shown = ("on" if value else "off") if isinstance(value, bool) else _one_line(value)
        lines.append((f"{what} {_one_line(name)} to {shown}", _label(home, acc)))
        # An answer to a refused change must not count once the user allows unlocking.
        covers.append([acc.id, name, value, bool(refused)])
    text = "\n".join(
        f"{what}: {', '.join(label for _, label in group)}" for what, group in groupby(lines, lambda x: x[0])
    )
    if _shown_length(text) > MAX_CARD:
        raise ToolError({
            "error": f"Nothing was written. The text the user has to approve is longer than the {MAX_CARD} "
                     f"characters every chat app can show. "
                     + ("Split the changes into smaller batches." if len(lines) > 1 else "Use a shorter value.")
        })
    if not single:
        if any(refusals):
            _shown_refused[_batch_key(changes)] = {i: r for i, r in enumerate(refusals) if r}
        else:
            _shown_refused.pop(_batch_key(changes), None)
    return RequestApproval(text, hashlib.sha256(json.dumps(covers).encode()).hexdigest())


def _one_line(text: Any) -> str:
    """Line breaks and repeated spaces as one space, so a name cannot fake a line of its own."""
    return " ".join(str(text).split())


def _label(home: Home, acc: Accessory) -> str:
    """The accessory's name, with its room and the start of its id when another visible accessory
    goes by that name too."""
    name = _one_line(acc.name)
    taken = {_one_line(n).lower() for a in home.accessories if a.id != acc.id for n in a.names()}
    if name and name.lower() not in taken:
        return name
    return f"{name} ({', '.join(filter(None, (_one_line(acc.room), acc.id[:8])))})".strip()


def _shown_length(text: str) -> int:
    """How long the text can get in a chat app: HTML-escaped, invisible characters as the escape
    Hermes shows for them, and the characters that UTF-16 needs two units for (Telegram) as two."""
    return sum(
        len(ch.encode("unicode_escape")) if ch in _BLANK or (ch != "\n" and unicodedata.category(ch)[0] == "C")
        else 2 if ch > "\uffff" else 1
        for ch in html.escape(text)
    )
