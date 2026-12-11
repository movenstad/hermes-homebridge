"""Behaviour tests against the fake Homebridge API. Run: python -m pytest tests"""

from __future__ import annotations

import importlib.util
import json
import ssl
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).parent))

from fake_homebridge import (  # noqa: E402
    OTP_USERNAME, PASSWORD, TLS_CERT, USERNAME, FakeHomebridge, layout_entry,
)


def _load_plugin():
    spec = importlib.util.spec_from_file_location(
        "hermes_homebridge", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hermes_homebridge"] = mod
    spec.loader.exec_module(mod)
    return mod


plugin = _load_plugin()
Accessory = sys.modules["hermes_homebridge.accessory"].Accessory
apply_layout = sys.modules["hermes_homebridge.home"].apply_layout


class FakeCtx:
    """Records what register() registers, like Hermes' PluginContext."""

    def __init__(self, config=None):
        self.config = config or {}
        self.tools, self.commands, self.skills = {}, {}, {}

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def register_tool(self, name, toolset, schema, handler, check_fn=None, **kw):
        assert schema["name"] == name and toolset == "homebridge"
        self.tools[name] = (handler, check_fn)

    def register_command(self, name, handler, description="", args_hint=""):
        self.commands[name] = handler

    def register_skill(self, name, path, description=""):
        assert Path(path).is_file()
        self.skills[name] = path


@pytest.fixture()
def hb(monkeypatch):
    fake = FakeHomebridge().start()
    monkeypatch.setenv("HOMEBRIDGE_USERNAME", USERNAME)
    monkeypatch.setenv("HOMEBRIDGE_PASSWORD", PASSWORD)
    monkeypatch.delenv("HOMEBRIDGE_URL", raising=False)
    ctx = FakeCtx({"url": fake.url})
    plugin.register(ctx)
    yield fake, ctx
    fake.stop()


def call(ctx, name, **args):
    handler, _ = ctx.tools[name]
    out = handler(args)
    assert isinstance(out, str)
    return json.loads(out)


def test_register_exposes_tools_command_skill(hb):
    _, ctx = hb
    assert set(ctx.tools) == {"hb_list_accessories", "hb_get_accessory", "hb_set", "hb_set_many"}
    assert "homebridge" in ctx.commands and "homebridge" in ctx.skills
    # manifest declares exactly what register() registers
    manifest = (ROOT / "plugin.yaml").read_text()
    for name in ctx.tools:
        assert f"- {name}" in manifest


def test_check_fn_needs_credentials_or_url(hb, monkeypatch):
    _, ctx = hb
    check = ctx.tools["hb_set"][1]
    assert check() is True
    monkeypatch.delenv("HOMEBRIDGE_PASSWORD")
    assert check() is True  # a URL alone may be a UI without authentication
    ctx.config["url"] = ""
    assert check() is False
    monkeypatch.setenv("HOMEBRIDGE_URL", "http://192.168.1.50:8581")
    assert check() is True


def test_list_and_filter(hb):
    fake, ctx = hb
    out = call(ctx, "hb_list_accessories")
    assert out["count"] == 5
    lamp = next(a for a in out["accessories"] if a["name"] == "Living Room Lamp")
    assert lamp["values"] == {"On": False, "Brightness": 40}
    assert lamp["writable"] == ["On", "Brightness", "BrightnessChange"]
    out = call(ctx, "hb_list_accessories", query="lamp")
    assert {a["name"] for a in out["accessories"]} == {"Living Room Lamp", "Kitchen Lamp"}
    assert fake.logins == 1  # token reused across calls


def test_set_by_name_and_string_value(hb):
    fake, ctx = hb
    out = call(ctx, "hb_set", accessory="living room lamp", characteristic="on", value="true")
    assert out["success"] and out["characteristic"] == "On"
    assert out["before"] is False and out["now"] is True
    assert out["requested"] is True and out["values"]["On"] is True
    assert fake.find(out["id"])["values"]["On"] == 1  # the API itself says 1
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="Brightness", value=75)
    assert out["now"] == 75
    assert fake.find(out["id"])["values"]["Brightness"] == 75


def test_ambiguous_name_returns_candidates(hb):
    fake, ctx = hb
    out = call(ctx, "hb_set", accessory="lamp", characteristic="On", value=True)
    assert "candidates" in out and len(out["candidates"]) == 2
    assert not any(m == "PUT" for m, _ in fake.requests)


def test_unknown_characteristic_lists_writable(hb):
    _, ctx = hb
    out = call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="Brightness", value=10)
    assert out["writable"] == ["On"]


def test_api_validation_error_is_reported(hb):
    _, ctx = hb
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="Brightness", value=150)
    assert "between 0 and 100" in out["error"]


def test_unlock_blocked_lock_allowed(hb):
    fake, ctx = hb
    out = call(ctx, "hb_set", accessory="Front Door", characteristic="LockTargetState", value=0)
    assert out.get("blocked") is True
    assert not any(m == "PUT" for m, _ in fake.requests)
    out = call(ctx, "hb_set", accessory="Front Door", characteristic="LockTargetState", value=1)
    assert out["success"]


def test_unlock_allowed_when_configured(hb):
    fake, ctx = hb
    ctx.config["allow_unsecure_actions"] = True
    out = call(ctx, "hb_set", accessory="Front Door", characteristic="LockTargetState", value="0")
    assert out["success"] and out["now"] == 0


def test_bools_reported_as_booleans(hb):
    fake, ctx = hb
    raw = next(s for s in fake.services if s["serviceName"] == "Kitchen Lamp")
    assert raw["values"]["On"] == 1 and raw["values"]["On"] is not True
    out = call(ctx, "hb_list_accessories", query="kitchen")
    assert out["accessories"][0]["values"]["On"] is True
    out = call(ctx, "hb_get_accessory", accessory="Kitchen Lamp")
    assert out["characteristics"][0]["value"] is True
    out = call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=0)
    assert out["before"] is True and out["now"] is False and out["requested"] is False
    # numeric characteristics stay numbers
    out = call(ctx, "hb_list_accessories", query="living")
    assert out["accessories"][0]["values"]["Brightness"] == 40
    assert "On off" in ctx.commands["homebridge"]("living")


def test_plumbing_hidden(hb):
    fake, ctx = hb
    out = call(ctx, "hb_list_accessories")
    assert out["count"] == 5
    assert "Protocol Information" not in {a["type"] for a in out["accessories"]}
    kitchen = next(a for a in out["accessories"] if a["name"] == "Kitchen Lamp")
    assert kitchen["values"] == {"On": True} and kitchen["writable"] == ["On"]
    # listing-only noise is still there in the full read, plumbing is not
    detail = call(ctx, "hb_get_accessory", accessory="Living Room Lamp")
    assert {c["type"] for c in detail["characteristics"]} == {
        "On", "Brightness", "BrightnessChange", "Resource", "StatusFault"}
    detail = call(ctx, "hb_get_accessory", accessory="Kitchen Lamp")
    assert [c["type"] for c in detail["characteristics"]] == ["On"]
    text = ctx.commands["homebridge"]("")
    assert "Transition" not in text and "Resource" not in text and "Protocol" not in text
    # BrightnessChange is only left out of listed values, so it can still be set
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="BrightnessChange", value=5)
    assert out["success"]


def test_fault_flag(hb):
    fake, ctx = hb
    lamp = lambda out: next(a for a in out["accessories"] if a["name"] == "Living Room Lamp")  # noqa: E731
    row = lamp(call(ctx, "hb_list_accessories"))
    assert "fault" not in row and "StatusFault" not in row["values"]
    assert "fault" not in call(ctx, "hb_get_accessory", accessory="Living Room Lamp")
    assert "fault" not in ctx.commands["homebridge"]("living")

    fake.set_value("Living Room Lamp", "StatusFault", 1)  # e.g. a Hue bulb at a switched-off wall
    row = lamp(call(ctx, "hb_list_accessories"))
    assert row["fault"] is True and "StatusFault" not in row["values"]
    detail = call(ctx, "hb_get_accessory", accessory="Living Room Lamp")
    assert detail["fault"] is True and "stale" in detail["fault_note"]
    assert next(c for c in detail["characteristics"] if c["type"] == "StatusFault")["value"] == 1
    assert "Living Room Lamp (Lightbulb) [fault, values may be stale]:" in ctx.commands["homebridge"]("living")
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True)
    assert out["success"] and out["fault"] is True and "unreachable" in out["fault_note"]


def test_tv_inputs_and_speaker(server):
    fake, ctx = server(tv=True)
    out = call(ctx, "hb_get_accessory", accessory="Den TV")
    assert out["inputs"] == [
        {"identifier": 1, "name": "Game Console"},
        {"identifier": 2, "name": "Streaming Box"},
        {"identifier": 3, "name": "Antenna", "hidden": True},
    ]
    speaker = next(s for s in fake.services if s["type"] == "TelevisionSpeaker")
    assert out["speaker"] == {"id": speaker["uniqueId"], "name": "Den TV Speaker"}
    # switch input, press a remote key, change the volume
    out = call(ctx, "hb_set", accessory="Den TV", characteristic="ActiveIdentifier", value=2)
    assert out["success"] and out["now"] == 2
    assert call(ctx, "hb_set", accessory="Den TV", characteristic="RemoteKey", value=11)["success"]
    out = call(ctx, "hb_set", accessory=speaker["uniqueId"], characteristic="VolumeSelector", value=0)
    assert out["success"]
    # an input is found by the name Apple Home gave it
    out = call(ctx, "hb_list_accessories", query="game console")
    assert [a["name"] for a in out["accessories"]] == ["HDMI 1"]
    # other accessories get no TV fields
    assert "inputs" not in call(ctx, "hb_get_accessory", accessory="Kitchen Lamp")


def test_get_accessory_detail(hb):
    _, ctx = hb
    out = call(ctx, "hb_get_accessory", accessory="Hallway Thermostat")
    target = next(c for c in out["characteristics"] if c["type"] == "TargetTemperature")
    assert target == {"type": "TargetTemperature", "value": 20.0, "format": "float", "read": True,
                      "write": True, "unit": "celsius", "min": 10, "max": 38, "step": 0.5}


def test_expired_token_relogs_once(hb):
    fake, ctx = hb
    call(ctx, "hb_list_accessories")
    fake.expire_tokens()
    out = call(ctx, "hb_list_accessories")
    assert out["count"] == 5 and fake.logins == 2


def test_wrong_password_is_clear_error(hb, monkeypatch):
    _, ctx = hb
    monkeypatch.setenv("HOMEBRIDGE_PASSWORD", "nope")
    out = call(ctx, "hb_list_accessories")
    assert "403" in out["error"] or "refused" in out["error"]


def test_unreachable_server(hb):
    _, ctx = hb
    ctx.config["url"] = "http://127.0.0.1:9"
    ctx.config["timeout_seconds"] = 3
    out = call(ctx, "hb_list_accessories")
    assert "Could not reach Homebridge" in out["error"]


def test_unresolvable_local_name_suggests_ip(hb):
    _, ctx = hb
    ctx.config["url"] = "http://no-such-host-hermes-test.local:8581"
    ctx.config["timeout_seconds"] = 3
    out = call(ctx, "hb_list_accessories")
    assert "Could not reach Homebridge" in out["error"]
    assert "Use the Homebridge host's IP address" in out["error"]


def test_slash_command(hb):
    _, ctx = hb
    text = ctx.commands["homebridge"]("thermostat")
    assert "Hallway Thermostat (Thermostat)" in text and "TargetTemperature 20" in text
    assert "5 accessories" in ctx.commands["homebridge"]("")


def _svc(fake, name):
    return next(s for s in fake.services if s["serviceName"] == name)


def set_rooms(fake):
    """Lounge and Study, each matched a different way, and an empty default room."""
    office_temp = _svc(fake, "Office Temperature")
    kitchen = _svc(fake, "Kitchen Lamp")
    fake.layouts[USERNAME] = [
        {"name": "Default Room", "isDefault": True, "services": []},
        {"name": "Lounge", "services": [
            layout_entry(_svc(fake, "Living Room Lamp")),
            layout_entry(_svc(fake, "Hallway Thermostat"), uniqueId="stale"),  # by nameBasedUniqueId
        ]},
        {"name": "Study", "services": [
            # by uniqueId, layout saved before nameBasedUniqueId existed
            layout_entry(kitchen, nameBasedUniqueId=None),
            # legacy entry: only name, serial, bridge and uuid still line up
            layout_entry(office_temp, uniqueId="old-id", nameBasedUniqueId=None),
        ]},
    ]


def test_no_rooms_set_up(hb):
    fake, ctx = hb
    out = call(ctx, "hb_list_accessories")
    assert "rooms" not in out and all("room" not in a for a in out["accessories"])
    out = call(ctx, "hb_list_accessories", room="Study")
    assert "No rooms are set up" in out["error"]
    assert "Default Room" not in ctx.commands["homebridge"]("")


def test_list_with_rooms(hb):
    fake, ctx = hb
    set_rooms(fake)
    out = call(ctx, "hb_list_accessories")
    assert out["rooms"] == ["Default Room", "Lounge", "Study"]
    rooms = {a["name"]: a["room"] for a in out["accessories"]}
    assert rooms == {
        "Living Room Lamp": "Lounge", "Hallway Thermostat": "Lounge",
        "Kitchen Lamp": "Study", "Office Temperature": "Study",
        "Front Door": "Default Room",  # not placed, so it sits in the default room like in the UI
    }
    # sorted in layout order
    assert [a["room"] for a in out["accessories"]] == ["Default Room", "Lounge", "Lounge", "Study", "Study"]


def test_room_filter_and_query(hb):
    fake, ctx = hb
    set_rooms(fake)
    out = call(ctx, "hb_list_accessories", room="study")
    assert {a["name"] for a in out["accessories"]} == {"Kitchen Lamp", "Office Temperature"}
    out = call(ctx, "hb_list_accessories", query="study lights")  # room word + plural type
    assert [a["name"] for a in out["accessories"]] == ["Kitchen Lamp"]
    out = call(ctx, "hb_list_accessories", room="Garage")
    assert out["error"] == "No room called 'Garage'." and out["rooms"] == ["Default Room", "Lounge", "Study"]


def test_set_and_get_by_room_words(hb):
    fake, ctx = hb
    set_rooms(fake)
    out = call(ctx, "hb_set", accessory="lounge lamp", characteristic="On", value=True)
    assert out["success"] and out["accessory"] == "Living Room Lamp"
    out = call(ctx, "hb_set", accessory="lamp", characteristic="On", value=True)
    assert {c["room"] for c in out["candidates"]} == {"Lounge", "Study"}
    assert call(ctx, "hb_get_accessory", accessory="Kitchen Lamp")["room"] == "Study"


def test_slash_command_groups_by_room(hb):
    fake, ctx = hb
    set_rooms(fake)
    text = ctx.commands["homebridge"]("")
    lines = text.splitlines()
    assert lines.index("Lounge:") < lines.index("- Living Room Lamp (Lightbulb): On off, Brightness 40")
    assert lines.index("Study:") > lines.index("Lounge:")
    assert "2 accessories matching 'study'" in ctx.commands["homebridge"]("study")


def test_layout_failure_only_loses_rooms(hb):
    fake, ctx = hb
    set_rooms(fake)
    fake.layout_broken = True
    out = call(ctx, "hb_list_accessories")
    assert out["count"] == 5 and "rooms" not in out


def test_configured_name_from_apple_home(hb):
    fake, ctx = hb
    out = call(ctx, "hb_list_accessories", query="upstairs")
    assert [a["name"] for a in out["accessories"]] == ["Hallway Thermostat"]
    assert out["accessories"][0]["other_names"] == ["Upstairs Heat"]
    assert "ConfiguredName" not in out["accessories"][0]["values"]
    fake.requests.clear()
    out = call(ctx, "hb_set", accessory="upstairs heat", characteristic="TargetTemperature", value=21)
    assert out["success"] and out["accessory"] == "Hallway Thermostat"
    # an exact name needs no layout request
    assert ("GET", "/api/accessories/layout") not in fake.requests
    assert call(ctx, "hb_get_accessory", accessory="Upstairs Heat")["other_names"] == ["Upstairs Heat"]
    assert "Hallway Thermostat (Thermostat) [also: Upstairs Heat]:" in ctx.commands["homebridge"]("hallway")


def test_ui_custom_name_without_rooms(hb):
    """A rename in the UI saves a layout with only the default room: names count, rooms do not."""
    fake, ctx = hb
    lamp = next(s for s in fake.services if s["serviceName"] == "Living Room Lamp")
    fake.layouts[USERNAME] = [{"name": "Default Room", "isDefault": True, "services": [
        layout_entry(lamp, customName="Reading Lamp"),
    ]}]
    out = call(ctx, "hb_list_accessories")
    assert "rooms" not in out and all("room" not in a for a in out["accessories"])
    row = next(a for a in out["accessories"] if a["name"] == "Living Room Lamp")
    assert row["other_names"] == ["Reading Lamp"]
    out = call(ctx, "hb_set", accessory="reading lamp", characteristic="On", value=True)
    assert out["success"] and out["accessory"] == "Living Room Lamp"
    assert call(ctx, "hb_get_accessory", accessory="Reading Lamp")["other_names"] == ["Reading Lamp"]
    text = ctx.commands["homebridge"]("")
    assert "Default Room:" not in text and "Living Room Lamp (Lightbulb) [also: Reading Lamp]" in text
    assert call(ctx, "hb_list_accessories", room="Default Room")["error"].startswith("No rooms are set up")


def test_other_names_skip_duplicates():
    acc = Accessory({"serviceName": "Desk Lamp", "values": {"ConfiguredName": "desk lamp"}}, ui_name="Desk Lamp")
    assert acc.other_names() == []
    acc = Accessory({"serviceName": "TV", "values": {"ConfiguredName": "Den TV"}}, ui_name="den tv")
    assert acc.other_names() == ["Den TV"]


def test_name_based_id_mismatch_does_not_fall_back():
    """Like the UI: when both sides have nameBasedUniqueId, it alone decides."""
    acc = Accessory({"uniqueId": "u1", "nameBasedUniqueId": "n1", "serviceName": "Lamp"})
    layout = [{"name": "Lounge", "isDefault": True, "services": []},
              {"name": "Study", "services": [{"name": "Lamp", "uniqueId": "u1", "nameBasedUniqueId": "n2"}]}]
    assert apply_layout(layout, [acc]) == ["Lounge", "Study"]
    assert acc.room == "Lounge"


def test_accessory_reads_values_the_same_way_everywhere():
    """The values map first, then the characteristic, with bools as true/false."""
    fake = FakeHomebridge()
    raw = next(s for s in fake.services if s["serviceName"] == "Living Room Lamp")
    raw = {**raw, "values": {}}  # some answers carry only serviceCharacteristics
    next(c for c in raw["serviceCharacteristics"] if c["type"] == "StatusFault")["value"] = 1
    acc = Accessory(raw)
    assert acc.value("On") is False and acc.value("Brightness") == 40
    assert acc.fault is True and acc.row()["fault"] is True
    assert acc.state() == {"On": False, "Brightness": 40}
    assert acc.value("NoSuchThing") is None
    fake.server.server_close()


def test_lowercase_unlock_is_refused(hb):
    fake, ctx = hb
    for name, value in (("locktargetstate", 0), ("LOCKTARGETSTATE", "0"), ("LockTargetState", False)):
        out = call(ctx, "hb_set", accessory="Front Door", characteristic=name, value=value)
        assert out.get("blocked") is True, (name, value)
    assert not any(m == "PUT" for m, _ in fake.requests)


def test_string_characteristic_keeps_string(hb):
    """The UI passes string formats through untouched, so "21" must stay a string."""
    fake, ctx = hb
    out = call(ctx, "hb_set", accessory="Hallway Thermostat", characteristic="ConfiguredName", value="21")
    assert out["success"] and out["requested"] == "21"
    assert _svc(fake, "Hallway Thermostat")["values"]["ConfiguredName"] == "21"


def test_failed_write_names_the_accessory(hb):
    _, ctx = hb
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="brightness", value=150)
    assert "between 0 and 100" in out["error"]
    assert out["accessory"] == "Living Room Lamp" and out["characteristic"] == "Brightness"


def test_one_list_request_per_call(server):
    fake, ctx = server(tv=True)
    lists = lambda: sum(1 for r in fake.requests if r == ("GET", "/api/accessories"))  # noqa: E731
    call(ctx, "hb_list_accessories")
    fake.requests.clear()
    out = call(ctx, "hb_get_accessory", accessory="Den TV")
    assert out["inputs"] and lists() == 1
    fake.requests.clear()
    call(ctx, "hb_set", accessory="Den TV", characteristic="Active", value=0)
    assert lists() == 1


def test_room_errors_reach_the_slash_command_too(hb):
    fake, ctx = hb
    set_rooms(fake)
    out = call(ctx, "hb_list_accessories", room="Garage")
    assert out["error"] == "No room called 'Garage'."
    assert ctx.commands["homebridge"]("garage") == "No accessories match 'garage'."


def test_unexpected_error_becomes_json(hb, monkeypatch):
    _, ctx = hb
    monkeypatch.setattr(Accessory, "row", lambda self: 1 / 0)
    out = call(ctx, "hb_list_accessories")
    assert "division by zero" in out["error"]
    monkeypatch.setattr(Accessory, "state", lambda self: 1 / 0)
    assert "division by zero" in ctx.commands["homebridge"]("")


# ------------------------------------------------------------------ hb_set_many


def change(accessory, characteristic, value):
    return {"accessory": accessory, "characteristic": characteristic, "value": value}


def puts(fake):
    return [p for m, p in fake.requests if m == "PUT"]


def test_set_many_runs_in_order_with_guard_per_change(hb):
    fake, ctx = hb
    out = call(ctx, "hb_set_many", changes=[
        change("Living Room Lamp", "Brightness", 30),
        change("living room lamp", "on", "true"),
        change("Front Door", "LockTargetState", 0),  # unlock: blocked, the rest go ahead
        change("Kitchen Lamp", "On", False),
        change("Kitchen Lamp", "On", False),  # an exact duplicate runs again
        change("Upstairs Heat", "TargetTemperature", 21),
    ])
    assert out["summary"] == {"done": 5, "blocked": 1}
    assert "not_started_reason" not in out and "Homebridge's view" in out["note"]
    results = out["results"]
    assert [r["status"] for r in results] == ["done", "done", "blocked", "done", "done", "done"]
    assert results[0] == {
        "accessory": "Living Room Lamp", "id": results[0]["id"], "characteristic": "Brightness",
        "requested": 30, "status": "done", "before": 40, "now": 30,
    }
    assert results[1]["characteristic"] == "On" and results[1]["requested"] is True
    assert results[1]["before"] is False and results[1]["now"] is True
    assert "allow_unsecure_actions" in results[2]["error"] and results[2]["blocked"] is True
    # the second change to the same accessory starts from the first one's read-back
    assert results[3]["before"] is True and results[4]["before"] is False
    assert results[5]["accessory"] == "Hallway Thermostat"
    assert all("values" not in r and "note" not in r for r in results)
    lamp, kitchen = _svc(fake, "Living Room Lamp"), _svc(fake, "Kitchen Lamp")
    assert len(puts(fake)) == 5 and puts(fake)[:2] == [f"/api/accessories/{lamp['uniqueId']}"] * 2
    assert lamp["values"] == {**lamp["values"], "On": 1, "Brightness": 30}
    assert kitchen["values"]["On"] == 0


def test_set_many_failures_do_not_stop_the_rest(hb):
    fake, ctx = hb
    out = call(ctx, "hb_set_many", changes=[
        change("Living Room Lamp", "Brightness", 150),  # refused by Homebridge
        change("Kitchen Lamp", "Brightness", 10),  # not writable on this accessory
        change("Kitchen Lamp", "On", False),
    ])
    assert out["summary"] == {"done": 1, "failed": 2}
    failed, missing, done = out["results"]
    assert failed["status"] == "failed" and "between 0 and 100" in failed["error"]
    assert failed["before"] == 40 and failed["now"] is None
    assert missing["status"] == "failed" and missing["writable"] == ["On"]
    assert done["status"] == "done" and done["now"] is False


def test_set_many_writes_nothing_when_a_name_does_not_resolve(hb):
    fake, ctx = hb
    out = call(ctx, "hb_set_many", changes=[
        change("Kitchen Lamp", "On", False),
        change("lamp", "On", False),
        change("Garage Light", "On", False),
    ])
    assert "Nothing was written" in out["error"] and "results" not in out
    ambiguous, unknown = out["problems"]
    assert ambiguous["index"] == 1 and ambiguous["accessory"] == "lamp"
    assert len(ambiguous["candidates"]) == 2
    assert unknown["index"] == 2 and "No accessory matches 'Garage Light'" in unknown["error"]
    assert puts(fake) == []


def test_set_many_checks_every_entry_first(hb):
    fake, ctx = hb
    out = call(ctx, "hb_set_many", changes=[
        change("Kitchen Lamp", "On", False),
        {"accessory": "Living Room Lamp", "characteristic": "On"},
        {"accessory": "", "characteristic": "On", "value": True},
        "Kitchen Lamp",
    ])
    assert "Nothing was written" in out["error"]
    assert [p["index"] for p in out["problems"]] == [1, 2, 3]
    assert "No value" in out["problems"][0]["error"]
    assert puts(fake) == []
    assert "No changes" in call(ctx, "hb_set_many", changes=[])["error"]
    assert "No changes" in call(ctx, "hb_set_many")["error"]
    out = call(ctx, "hb_set_many", changes=[change("Kitchen Lamp", "On", False)] * 21)
    assert "at most 20" in out["error"]
    assert puts(fake) == []
    # some models send the list as a JSON string
    out = call(ctx, "hb_set_many", changes=json.dumps([change("Kitchen Lamp", "On", False)]))
    assert out["summary"] == {"done": 1}


def test_set_many_skips_faulted_accessories(hb):
    fake, ctx = hb
    fake.set_value("Living Room Lamp", "StatusFault", 1)
    out = call(ctx, "hb_set_many", changes=[
        change("Living Room Lamp", "On", True),
        change("Kitchen Lamp", "On", False),
    ])
    assert out["summary"] == {"done": 1, "skipped_fault": 1}
    skipped = out["results"][0]
    assert skipped["status"] == "skipped_fault" and skipped["requested"] is True
    assert skipped["before"] is False and skipped["now"] is None
    assert "unreachable" in out["fault_note"]
    assert puts(fake) == [f"/api/accessories/{_svc(fake, 'Kitchen Lamp')['uniqueId']}"]


def test_set_many_fault_in_read_back_is_not_done(hb):
    fake, ctx = hb

    def unreachable(service):  # the device plugin loses the bulb right after the write
        if service["serviceName"] == "Kitchen Lamp":
            fake.set_value("Kitchen Lamp", "StatusFault", 1)

    _svc(fake, "Kitchen Lamp")["serviceCharacteristics"].append(
        {"type": "StatusFault", "value": 0, "format": "uint8", "canRead": True, "canWrite": False})
    fake.after_put = unreachable
    out = call(ctx, "hb_set_many", changes=[
        change("Kitchen Lamp", "On", False),
        change("Kitchen Lamp", "On", True),
    ])
    assert out["summary"] == {"failed": 1, "skipped_fault": 1}
    failed = out["results"][0]
    assert failed["status"] == "failed" and failed["fault"] is True and failed["now"] is False
    assert len(puts(fake)) == 1


def test_set_many_flags_a_read_back_that_differs(server):
    fake, ctx = server(tv=True)

    def slow_plugin(service):  # a polling plugin still reports the old value
        if service["serviceName"] == "Kitchen Lamp":
            fake.set_value("Kitchen Lamp", "On", 1)

    fake.after_put = slow_plugin
    out = call(ctx, "hb_set_many", changes=[
        change("Kitchen Lamp", "On", False),
        change("Den TV", "RemoteKey", 11),  # write-only: now is at most the last key sent
    ])
    assert out["summary"] == {"done": 2}
    differs, remote = out["results"]
    assert differs["now"] is True and differs["differs"] is True
    assert "differs" not in remote


def test_set_many_stops_starting_writes_near_the_time_limit(hb, monkeypatch):
    fake, ctx = hb
    batch = sys.modules["hermes_homebridge.batch"]
    ticks = iter([0, 0, batch.TIME_BUDGET_SECONDS + 1, batch.TIME_BUDGET_SECONDS + 2])
    monkeypatch.setattr(batch, "_now", lambda: next(ticks))
    out = call(ctx, "hb_set_many", changes=[
        change("Kitchen Lamp", "On", False),
        change("Living Room Lamp", "On", True),
        change("Living Room Lamp", "Brightness", 80),
    ])
    assert out["summary"] == {"done": 1, "not_started": 2}
    assert "again" in out["not_started_reason"]
    assert [r["status"] for r in out["results"]] == ["done", "not_started", "not_started"]
    assert out["results"][2]["requested"] == 80 and out["results"][2]["before"] == 40
    assert len(puts(fake)) == 1


def test_set_many_reads_the_list_once(hb):
    fake, ctx = hb
    call(ctx, "hb_list_accessories")
    fake.requests.clear()
    call(ctx, "hb_set_many", changes=[change("Kitchen Lamp", "On", False), change("Front Door", "LockTargetState", 1)])
    assert sum(1 for r in fake.requests if r == ("GET", "/api/accessories")) == 1


@pytest.fixture()
def server(monkeypatch):
    """Start a FakeHomebridge with options; returns (fake, ctx) with plugin registered."""
    started = []

    def start(config=None, **fake_opts):
        fake = FakeHomebridge(**fake_opts).start()
        started.append(fake)
        ctx = FakeCtx({"url": fake.url, "timeout_seconds": 5, **(config or {})})
        plugin.register(ctx)
        return fake, ctx

    monkeypatch.setenv("HOMEBRIDGE_USERNAME", USERNAME)
    monkeypatch.setenv("HOMEBRIDGE_PASSWORD", PASSWORD)
    monkeypatch.delenv("HOMEBRIDGE_URL", raising=False)
    yield start
    for fake in started:
        fake.stop()


def test_https_self_signed_rejected_with_hint(server):
    _, ctx = server(tls=True)
    out = call(ctx, "hb_list_accessories")
    assert "not trusted" in out["error"] and "ca_file" in out["error"] and "verify_ssl" in out["error"]


def test_https_without_verification(server):
    _, ctx = server(tls=True, config={"verify_ssl": False})
    assert call(ctx, "hb_list_accessories")["count"] == 5
    ctx.config["verify_ssl"] = "false"  # string from hermes config set works too
    assert call(ctx, "hb_list_accessories")["count"] == 5


def test_https_with_ca_file(server):
    fake, ctx = server(tls=True, config={"ca_file": str(TLS_CERT)})
    # the certificate only names localhost, like the UI's default self-signed one
    out = call(ctx, "hb_list_accessories")
    assert "does not name this host" in out["error"] and "selfSignedHostnames" in out["error"]
    ctx.config["url"] = f"https://localhost:{fake.port}"
    assert call(ctx, "hb_list_accessories")["count"] == 5


def test_missing_ca_file(server):
    _, ctx = server(tls=True, config={"ca_file": "/nonexistent/cert.pem"})
    out = call(ctx, "hb_list_accessories")
    assert "Could not load the certificate in ca_file" in out["error"]
    assert "Could not load the certificate" in ctx.commands["homebridge"]("")


def test_https_url_for_plain_http_server(server):
    fake, ctx = server()
    ctx.config["url"] = f"https://127.0.0.1:{fake.port}"
    out = call(ctx, "hb_list_accessories")
    assert "plain HTTP" in out["error"]


def test_plain_http_hint_for_old_and_new_openssl():
    """OpenSSL words the same mix-up differently by version; the hint must follow both."""
    from hermes_homebridge.client import _tls_hint
    for text in ("[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1000)",
                 "[SSL: RECORD_LAYER_FAILURE] record layer failure (_ssl.c:1085)"):
        assert "plain HTTP" in _tls_hint(ssl.SSLError(1, text))
    assert _tls_hint(ssl.SSLError(1, "[SSL] handshake failure")) == ""


def test_ui_without_authentication(server, monkeypatch):
    monkeypatch.delenv("HOMEBRIDGE_USERNAME")
    monkeypatch.delenv("HOMEBRIDGE_PASSWORD")
    fake, ctx = server(auth="none")
    assert ctx.tools["hb_list_accessories"][1]() is True
    assert call(ctx, "hb_list_accessories")["count"] == 5
    assert ("POST", "/api/auth/noauth") in fake.requests
    assert not any(p == "/api/auth/login" for _, p in fake.requests)


def test_no_credentials_but_ui_needs_login(server, monkeypatch):
    monkeypatch.delenv("HOMEBRIDGE_USERNAME")
    monkeypatch.delenv("HOMEBRIDGE_PASSWORD")
    _, ctx = server()
    out = call(ctx, "hb_list_accessories")
    assert "requires a login" in out["error"]


def test_only_one_credential_set(server, monkeypatch):
    monkeypatch.delenv("HOMEBRIDGE_PASSWORD")
    _, ctx = server(auth="none")
    out = call(ctx, "hb_list_accessories")
    assert "Only one of HOMEBRIDGE_USERNAME and HOMEBRIDGE_PASSWORD" in out["error"]


def test_user_with_2fa(server, monkeypatch):
    monkeypatch.setenv("HOMEBRIDGE_USERNAME", OTP_USERNAME)
    _, ctx = server()
    out = call(ctx, "hb_list_accessories")
    assert "two-factor" in out["error"] and "without 2FA" in out["error"]


def test_connect_reuses_client_until_settings_change(server):
    from hermes_homebridge.client import connect
    from hermes_homebridge.settings import Settings
    fake, ctx = server(tls=True, config={"verify_ssl": False})
    settings = Settings(ctx)
    assert connect(settings) is connect(settings)
    first = connect(settings)
    ctx.config["timeout_seconds"] = 7
    assert connect(settings) is not first and connect(settings).timeout == 7.0
    ctx.config["verify_ssl"] = True  # now the self-signed certificate is checked again
    assert "not trusted" in call(ctx, "hb_list_accessories")["error"]


def test_url_normalisation():
    from hermes_homebridge.client import normalize_url
    assert normalize_url("http://homebridge.local:8581/login") == "http://homebridge.local:8581"
    assert normalize_url("192.168.1.50:8581/") == "http://192.168.1.50:8581"
