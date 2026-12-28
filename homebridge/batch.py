"""A batch: several changes in one tool call, run one after another.

Every change names its accessory; a batch never picks accessories by room or query, so what
gets switched is exactly what the agent listed. All names are resolved before anything is
written. Then each change goes through ``write()`` in the order given, with its own outcome:
one failure, guard refusal or unexpected error does not stop the rest.

Writes are not run in parallel. Each PUT makes the Homebridge UI reload every service from
every bridge before it sets the value (``setAccessoryCharacteristic`` in homebridge-config-ui-x
``accessories.service.ts``), which is slow on small hosts. Hermes ends a tool call after 420
seconds by default and a plugin cannot raise that, so no new write starts once the call has run for
``TIME_BUDGET_SECONDS``, reads included; the rest come back as ``not_started``. The two lookups for
the approval (``approval.py``) count toward the 420 seconds too, the user's thinking time does not.
"""

from __future__ import annotations

from typing import Any, Optional

from .accessory import NOT_RESPONDING_NOTE, Accessory
from .client import clock
from .home import Home, ToolError
from .write import DIFFERS_NOTE, READ_BACK_NOTE, describe, unexpected, write_and_read_back

MAX_CHANGES = 20  # Hermes checks it, from the signature of hb_set_many
TIME_BUDGET_SECONDS = 260.0
STATUSES = ("done", "failed", "unconfirmed", "blocked", "skipped_fault", "not_started")

_now = clock  # the token expiry's clock, which counts system suspend; replaced in tests

READ_BACK_FAULT = (
    "Homebridge accepted the write, but the read-back reports a fault, so the device may not "
    "have changed."
)


ResolvedChange = tuple[Accessory, str, Any]  # accessory, characteristic, value


def resolve_one(home: Home, change: dict) -> ResolvedChange:
    """One change with its accessory. Raises ToolError when the name does not resolve."""
    characteristic = change["characteristic"].strip()
    if not characteristic:
        raise ToolError({"error": "No characteristic given (for example On, Brightness, TargetTemperature)."})
    return home.find(change["accessory"].strip()), characteristic, change["value"]


def resolve(home: Home, changes: list[dict]) -> list[ResolvedChange]:
    """Every change with its accessory. Raises ToolError listing each change that has a problem,
    so nothing is written when any name does not resolve."""
    home.accessories  # a problem with the whole home (the filter's layout) is not per change
    resolved, problems = [], []
    for i, change in enumerate(changes):
        try:
            resolved.append(resolve_one(home, change))
        except ToolError as exc:
            problems.append({"index": i, "accessory": change["accessory"].strip(), **exc.payload})
    if problems:
        raise ToolError({
            "error": f"Nothing was written: {len(problems)} of {len(changes)} changes have a "
                     f"problem. Fix them (pick candidates by id) and send the whole list again.",
            "problems": problems,
        })
    return resolved


def _result(acc: Accessory, characteristic: str, value: Any, status: str) -> dict:
    return {**describe(acc, characteristic, value), "status": status, "now": None}


def write_batch(
    home: Home, changes: list[dict], *, allow_unsecure: bool, refused: Optional[dict[int, dict]] = None
) -> dict:
    """Resolve every change (accessory, characteristic and value), then write them in order.
    ``refused`` holds the refusals the user already saw, by index. Those are not tried again.
    Returns the tool's answer: a ``summary`` of counts per status, and one result per change in
    the order given."""
    start, stopped = _now(), False  # reading the accessory list counts toward the time limit too
    resolved = resolve(home, changes)
    latest: dict[str, Accessory] = {}  # the newest read-back of each accessory written to
    results: list[dict] = []
    fault_notes: dict[str, None] = {}  # one of each, in order
    for i, (acc, characteristic, value) in enumerate(resolved):
        acc = latest.get(acc.id, acc)
        if not stopped and _now() - start >= TIME_BUDGET_SECONDS:
            stopped = True
        try:
            if stopped:
                results.append(_result(acc, characteristic, value, "not_started"))
                continue
            if acc.fault and not acc.read_only:  # read-only is the lasting reason: write() says so
                results.append(_result(acc, characteristic, value, "skipped_fault"))
                fault_notes[acc.fault_note] = None
                continue
            if refused and i in refused:
                out, updated = refused[i], acc
            else:
                out, updated = write_and_read_back(
                    home.client, acc, characteristic, value, allow_unsecure=allow_unsecure
                )
            latest[acc.id] = updated
            if out.get("blocked"):
                result = _result(acc, characteristic, value, "blocked")
                result.update(error=out["error"], blocked=True)
                if out.get("read_only"):
                    result["read_only"] = True
            elif out.get("unconfirmed"):
                result = _result(acc, characteristic, value, "unconfirmed")
                result["note"] = out["note"]
            elif "error" in out:
                result = _result(acc, characteristic, value, "failed")
                result["error"] = out["error"]
                if "writable" in out:
                    result["writable"] = out["writable"]
            else:
                result = _result(acc, characteristic, value, "done")
                result["now"] = out["now"]
                if out.get("fault"):
                    result.update(status="failed", error=READ_BACK_FAULT)
            result.update({k: out[k] for k in ("differs", "not_responding", "fault") if k in out})
            if out.get("fault"):
                fault_notes[out["fault_note"]] = None
        except Exception:
            out = unexpected(acc, characteristic, value)
            del out["unconfirmed"]
            result = {**out, "status": "unconfirmed", "now": None}
        results.append(result)

    counts = {s: sum(1 for r in results if r["status"] == s) for s in STATUSES}
    answer: dict[str, Any] = {
        "summary": {s: n for s, n in counts.items() if n},
        "note": READ_BACK_NOTE,
    }
    if stopped:
        answer["not_started_reason"] = (
            f"No new write starts after {TIME_BUDGET_SECONDS:g} seconds, so the call ends inside "
            f"Hermes' time limit; each write makes Homebridge reload every accessory. Send the "
            f"not_started changes again in a new call."
        )
    if any("differs" in r for r in results):
        answer["note"] += " " + DIFFERS_NOTE
    if any("not_responding" in r for r in results):
        answer["not_responding_note"] = NOT_RESPONDING_NOTE
    if fault_notes:
        answer["fault_note"] = " ".join(fault_notes)
    answer["results"] = results
    return answer
