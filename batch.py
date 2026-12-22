"""A batch: several changes in one tool call, run one after another.

Every change names its accessory; a batch never picks accessories by room or query, so what
gets switched is exactly what the agent listed. All names are resolved before anything is
written. Then each change goes through ``write()`` in the order given, with its own outcome:
one failure, guard refusal or unexpected error does not stop the rest.

Writes are not run in parallel. Each PUT makes the Homebridge UI reload every service from
every bridge before it sets the value (``setAccessoryCharacteristic`` in homebridge-config-ui-x
``accessories.service.ts``), which is slow on small hosts. Hermes ends a tool call after 420
seconds by default and a plugin cannot raise that, so no new write starts once the call has run for
``TIME_BUDGET_SECONDS``, reads included; the rest come back as ``not_started``.
"""

from __future__ import annotations

import json
from typing import Any

from .accessory import NOT_RESPONDING_NOTE, Accessory
from .client import clock
from .home import Home, ToolError
from .write import DIFFERS_NOTE, READ_BACK_NOTE, describe, unexpected, write_and_read_back

MAX_CHANGES = 20
TIME_BUDGET_SECONDS = 300.0
STATUSES = ("done", "failed", "unconfirmed", "blocked", "skipped_fault", "not_started")

_now = clock  # the token expiry's clock, which counts system suspend; replaced in tests

READ_BACK_FAULT = (
    "Homebridge accepted the write, but the read-back reports a fault, so the device may not "
    "have changed."
)


def _parse(changes: Any) -> list:
    """The changes as a list. Some models send the array as a JSON string."""
    if isinstance(changes, str) and changes.strip():
        try:
            changes = json.loads(changes)
        except ValueError:
            raise ToolError({"error": "changes must be a list of {accessory, characteristic, value}."})
    if changes is None or changes == "" or changes == []:
        raise ToolError({"error": "No changes given. Pass a list of {accessory, characteristic, value}."})
    if not isinstance(changes, list):
        raise ToolError({"error": "changes must be a list of {accessory, characteristic, value}."})
    if len(changes) > MAX_CHANGES:
        raise ToolError({
            "error": f"{len(changes)} changes in one call; send at most {MAX_CHANGES} and put the "
                     f"rest in another call.",
        })
    return changes


def _resolve(home: Home, changes: list) -> list[tuple[Accessory, str, Any]]:
    """Every change with its accessory. Raises ToolError listing each change that has a problem,
    so nothing is written when any name does not resolve."""
    home.accessories  # a problem with the whole home (the filter's layout) is not per change
    resolved, problems = [], []
    for i, entry in enumerate(changes):
        if not isinstance(entry, dict):
            problems.append({"index": i, "error": "Each change needs accessory, characteristic and value."})
            continue
        name = str(entry.get("accessory") or "").strip()
        characteristic = str(entry.get("characteristic") or "").strip()
        problem: dict = {}
        if not characteristic:
            problem = {"error": "No characteristic given (for example On, Brightness, TargetTemperature)."}
        elif "value" not in entry:
            problem = {"error": "No value given."}
        else:
            try:
                resolved.append((home.find(name), characteristic, entry["value"]))
            except ToolError as exc:
                problem = exc.payload
        if problem:
            problems.append({"index": i, "accessory": name, **problem})
    if problems:
        raise ToolError({
            "error": f"Nothing was written: {len(problems)} of {len(changes)} changes have a "
                     f"problem. Fix them (pick candidates by id) and send the whole list again.",
            "problems": problems,
        })
    return resolved


def _result(acc: Accessory, characteristic: str, value: Any, status: str) -> dict:
    return {**describe(acc, characteristic, value), "status": status, "now": None}


def write_batch(home: Home, changes: Any, *, allow_unsecure: bool) -> dict:
    """Resolve every change, then write them in order. Returns the tool's answer: a ``summary``
    of counts per status, and one result per change in the order given."""
    start, stopped = _now(), False  # reading the accessory list counts toward the time limit too
    resolved = _resolve(home, _parse(changes))
    latest: dict[str, Accessory] = {}  # the newest read-back of each accessory written to
    results: list[dict] = []
    fault_notes: dict[str, None] = {}  # one of each, in order
    for acc, characteristic, value in resolved:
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
