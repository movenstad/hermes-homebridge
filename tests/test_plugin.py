"""Behaviour tests against the fake Homebridge API. Run: python -m pytest tests"""

from __future__ import annotations

import ast
import contextvars
import copy
import importlib.util
import json
import re
import socket
import ssl
import sys
import threading
import time
from functools import partial
from pathlib import Path

import pytest
from hermes_sdk import tool as tool_events
from hermes_sdk.testing import FakeSecrets, FakeServices, FakeSettings, TestHost
from hermes_sdk.tools import ArgumentError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).parent))

from fake_homebridge import (  # noqa: E402
    BRIDGE_TIMED_OUT, HANG_UP, OTP_USERNAME, PASSWORD, REFUSED_PIN, TLS_CERT, USERNAME, WRITE_ONLY,
    FakeHomebridge, layout_entry, outlet,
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
Accessory = sys.modules["hermes_homebridge.homebridge.accessory"].Accessory
apply_layout = sys.modules["hermes_homebridge.homebridge.home"].apply_layout


MANIFEST = (ROOT / "plugin.yaml").read_text()
# Hermes refuses to read any other secret for the plugin, and so do the tests.
DECLARED_ENV = set(re.findall(r"^  - name: (\w+)$", MANIFEST, re.MULTILINE))
SECRETS = {}  # the active profile's secrets, see the fixture


class FakeCtx:
    """The plugin in the SDK's offline host, with this test's settings and secrets."""

    def __init__(self, config=None):
        self.config = config or {}
        self.tools = {t.name: (partial(self._call, t.name), partial(self._run, "is_tool_available", t.name))
                      for t in plugin.plugin.tools}
        self.commands = {"homebridge": partial(self._run, "run_command", "homebridge")}

    def fake_settings(self):
        return FakeSettings(self.config)

    @property
    def services(self):
        return FakeServices(settings=self.fake_settings(), secrets=FakeSecrets(SECRETS, declared=DECLARED_ENV))

    def _run(self, method, *args):
        with TestHost(plugin.plugin, services=self.services) as host:
            return getattr(host, method)(*args)

    def fire(self, event, name, args):
        """What the plugin's one subscription to this event answers, None when it has nothing to say."""
        [answer] = self._run("fire_hook", event, {"tool_name": name, "args": args})
        return answer

    def _call(self, name, args):
        try:
            return self._run("call_tool", name, args)
        except ArgumentError as refused:  # Hermes answers this itself, the tool does not run
            return json.dumps({"error": str(refused), "error_type": "invalid_arguments"})


@pytest.fixture(autouse=True)
def secrets():
    """The test seam for credentials: the active profile's secrets, as the SDK hands them out.
    Tests change this dict, never os.environ."""
    SECRETS.clear()
    SECRETS.update(HOMEBRIDGE_USERNAME=USERNAME, HOMEBRIDGE_PASSWORD=PASSWORD)
    return SECRETS


@pytest.fixture(autouse=True)
def fresh_clients():
    """A new fake server can get the port of an earlier one, and with it that test's client."""
    sys.modules["hermes_homebridge.homebridge.client"]._clients.clear()


@pytest.fixture()
def hb():
    fake = FakeHomebridge().start()
    ctx = FakeCtx({"url": fake.url})
    yield fake, ctx
    fake.stop()


def call(ctx, name, **args):
    handler, _ = ctx.tools[name]
    out = handler(args)
    assert isinstance(out, str)
    return json.loads(out, parse_constant=lambda c: pytest.fail(f"{c} is not valid JSON"))


def test_plugin_declares_tools_command_skill():
    tools = {t.name: t for t in plugin.plugin.tools}
    assert set(tools) == {"hb_list_accessories", "hb_get_accessory", "hb_set", "hb_set_many"}
    # users pick this toolset in `hermes tools`; another name would drop their choice
    assert all(t.toolset == "homebridge" and t.available for t in tools.values())
    extensions = {type(e).__name__: e for e in plugin.plugin.extensions}
    assert extensions["SlashCommand"].name == "homebridge"
    assert extensions["Skill"].name == "homebridge" and (ROOT / extensions["Skill"].path).is_file()
    # manifest declares exactly what the plugin does
    for name in tools:
        assert f"- {name}" in MANIFEST
    assert DECLARED_ENV == {"HOMEBRIDGE_URL", "HOMEBRIDGE_USERNAME", "HOMEBRIDGE_PASSWORD"}
    # the filter settings are declared, so Hermes Desktop shows them in the settings form
    for key in ("accessory_denylist", "accessory_allowlist", "read_only_accessories"):
        assert f"  {key}:\n    type: list" in MANIFEST


def test_check_fn_needs_credentials_or_url(hb, secrets):
    _, ctx = hb
    check = ctx.tools["hb_set"][1]
    assert check() is True
    del secrets["HOMEBRIDGE_PASSWORD"]
    assert check() is True  # a URL alone may be a UI without authentication
    ctx.config["url"] = ""
    assert check() is False
    secrets["HOMEBRIDGE_URL"] = "http://192.168.1.50:8581"
    assert check() is True


def test_list_and_filter(hb):
    fake, ctx = hb
    out = call(ctx, "hb_list_accessories")
    assert out["count"] == 5
    assert call(ctx, "hb_list_accessories", query=None, room=None) == out  # models send null for "left out"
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
    fake, ctx = hb
    uid = _svc(fake, "Living Room Lamp")["uniqueId"]
    fake.answers[("PUT", f"/api/accessories/{uid}")] = (400, {"message": "Device said no"}, {})
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="Brightness", value=50)
    assert out["error"] == "Homebridge answered HTTP 400: Device said no"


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
    assert "StatusFault 1" in detail["fault_note"]
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True)
    assert out["success"] and out["fault"] is True and "unreachable" in out["fault_note"]


def test_status_active_false_is_a_fault(hb):
    fake, ctx = hb
    sensor = lambda out: next(a for a in out["accessories"] if a["name"] == "Office Temperature")  # noqa: E731
    row = sensor(call(ctx, "hb_list_accessories"))
    assert "fault" not in row and row["values"] == {"CurrentTemperature": 21.5}

    fake.set_value("Office Temperature", "StatusActive", 0)  # the sensor reports it is not working
    row = sensor(call(ctx, "hb_list_accessories"))
    assert row["fault"] is True and row["values"] == {"CurrentTemperature": 21.5}
    detail = call(ctx, "hb_get_accessory", accessory="Office Temperature")
    assert detail["fault"] is True and "StatusActive false" in detail["fault_note"]
    assert "stale" in detail["fault_note"]
    assert next(c for c in detail["characteristics"] if c["type"] == "StatusActive")["value"] is False
    text = ctx.commands["homebridge"]("office")
    assert "Office Temperature (Temperature Sensor) [fault, values may be stale]: CurrentTemperature 21.5" in text
    assert "StatusActive" not in text
    out = call(ctx, "hb_set_many", changes=[change("Office Temperature", "CurrentTemperature", 20)])
    assert out["summary"] == {"skipped_fault": 1} and "StatusActive false" in out["fault_note"]
    assert puts(fake) == []

    # both signals: one note, the StatusFault one
    _svc(fake, "Office Temperature")["serviceCharacteristics"].append(
        {"type": "StatusFault", "value": 1, "format": "uint8", "canRead": True, "canWrite": False})
    note = call(ctx, "hb_get_accessory", accessory="Office Temperature")["fault_note"]
    assert "StatusFault 1" in note and "StatusActive" not in note

    # a sensor without StatusActive is not faulted
    svc = _svc(fake, "Office Temperature")
    svc["serviceCharacteristics"] = [c for c in svc["serviceCharacteristics"] if c["type"] == "CurrentTemperature"]
    svc["values"] = {"CurrentTemperature": 21.5}
    row = sensor(call(ctx, "hb_list_accessories"))
    assert "fault" not in row and row["values"] == {"CurrentTemperature": 21.5}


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
    # other accessories get no TV fields
    assert "inputs" not in call(ctx, "hb_get_accessory", accessory="Kitchen Lamp")


def tv_inputs(fake):
    return [s for s in fake.services if s["type"] == "InputSource"]


def test_tv_inputs_are_folded_out_of_listings(server):
    _, ctx = server(tv=True)
    out = call(ctx, "hb_list_accessories")
    tv = {"Den TV", "Den TV Speaker"}
    assert tv <= names(out) and not {"HDMI 1", "HDMI 2", "HDMI 3"} & names(out)
    # the 5 accessories of the home without a TV, plus the Television and its speaker
    assert out["count"] == len(out["accessories"]) == 7
    assert "Input Source" not in {a["type"] for a in out["accessories"]}
    assert "hidden_by_filter" not in out


def test_query_matching_only_tv_inputs_lists_nothing(server):
    _, ctx = server(tv=True)
    out = call(ctx, "hb_list_accessories", query="game console")  # an input's Apple Home name
    assert out == {"count": 0, "accessories": []}
    assert call(ctx, "hb_list_accessories", query="hdmi")["count"] == 0
    assert ctx.commands["homebridge"]("game console") == "No accessories match 'game console'."
    text = ctx.commands["homebridge"]("den")
    assert "2 accessories matching 'den'" in text and "HDMI" not in text
    assert "7 accessories" in ctx.commands["homebridge"]("")


def test_tv_inputs_are_found_by_id_and_both_names(server):
    fake, ctx = server(tv=True)
    hdmi2 = next(s for s in tv_inputs(fake) if s["serviceName"] == "HDMI 2")
    for name in (hdmi2["uniqueId"], "HDMI 2", "streaming box"):
        out = call(ctx, "hb_get_accessory", accessory=name)
        assert out["id"] == hdmi2["uniqueId"] and out["other_names"] == ["Streaming Box"], name
    for name in (hdmi2["uniqueId"], "hdmi 2"):
        out = call(ctx, "hb_set", accessory=name, characteristic="IsConfigured", value=1)
        assert out["success"] and out["accessory"] == "HDMI 2", name
    out = call(ctx, "hb_set", accessory="Streaming Box", characteristic="ConfiguredName", value="Media Box")
    assert out["success"] and out["accessory"] == "HDMI 2"
    out = call(ctx, "hb_set_many", changes=[
        change("HDMI 1", "IsConfigured", 0),
        change(hdmi2["uniqueId"], "IsConfigured", 0),
        change("media box", "ConfiguredName", "Streaming Box"),
    ])
    assert out["summary"] == {"done": 3}
    assert [r["accessory"] for r in out["results"]] == ["HDMI 1", "HDMI 2", "HDMI 2"]


def test_tv_inputs_are_folded_in_room_listings(server):
    fake, ctx = server(tv=True)
    set_rooms(fake)
    # the TV goes in a room; the UI never places an input, so they sit in the default room
    fake.layouts[USERNAME][1]["services"] += [layout_entry(_svc(fake, "Den TV")),
                                              layout_entry(_svc(fake, "Den TV Speaker"))]
    out = call(ctx, "hb_list_accessories", room="Default Room")
    assert names(out) == {"Front Door"} and out["count"] == 1
    out = call(ctx, "hb_list_accessories", room="Lounge")
    assert names(out) == {"Living Room Lamp", "Hallway Thermostat", "Den TV", "Den TV Speaker"}
    assert out["count"] == len(out["accessories"])
    assert "HDMI" not in ctx.commands["homebridge"]("")


def test_tv_inputs_are_listed_when_their_tv_is_hidden_by_the_filter(server):
    _, ctx = server(tv=True, config={"accessory_denylist": ["type:Television"]})
    out = call(ctx, "hb_list_accessories")
    assert {"HDMI 1", "HDMI 2", "HDMI 3", "Den TV Speaker"} <= names(out)
    assert "Den TV" not in names(out) and out["hidden_by_filter"] == 1
    assert [a["name"] for a in call(ctx, "hb_list_accessories", query="game console")["accessories"]] == ["HDMI 1"]


def test_tv_input_without_a_tv_is_listed(server):
    fake, ctx = server(tv=True)
    fake.services = [s for s in fake.services if s["type"] != "Television"]
    out = call(ctx, "hb_list_accessories")
    assert {"HDMI 1", "HDMI 2", "HDMI 3", "Den TV Speaker"} <= names(out)
    assert out["count"] == len(out["accessories"])


def test_tv_input_on_another_accessory_or_bridge_is_listed(server):
    fake, ctx = server(tv=True)
    for s in tv_inputs(fake)[:2]:
        s["aid"] = 8
    tv_inputs(fake)[2]["instance"] = {**tv_inputs(fake)[2]["instance"], "username": "0E:11:22:33:44:66"}
    assert {"HDMI 1", "HDMI 2", "HDMI 3"} <= names(call(ctx, "hb_list_accessories"))
    assert "inputs" not in call(ctx, "hb_get_accessory", accessory="Den TV")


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


def test_wrong_password_is_clear_error(hb, secrets):
    _, ctx = hb
    secrets["HOMEBRIDGE_PASSWORD"] = "nope"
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
    for name, value in (("locktargetstate", 0), ("LOCKTARGETSTATE", "0"), ("lockTargetState", " 0.0 ")):
        out = call(ctx, "hb_set", accessory="Front Door", characteristic=name, value=value)
        assert out.get("blocked") is True, (name, value)
    for name in ("locktargetstate", "LockTargetState"):  # a bool is no lock state: refused as invalid
        out = call(ctx, "hb_set", accessory="Front Door", characteristic=name, value=False)
        assert "must be a number" in out["error"] and "success" not in out
    assert not any(m == "PUT" for m, _ in fake.requests)


def test_fake_parses_like_the_ui():
    """The UI reads a leading number (Number.parseInt), so "0abc" unlocks. The plugin must
    refuse such values itself, see test_malformed_guarded_values_are_never_sent."""
    fake_mod = sys.modules["fake_homebridge"]
    assert fake_mod.parse_int("0abc") == 0 and fake_mod.parse_int(" 1.9") == 1
    assert fake_mod.parse_int(0.9) == 0 and fake_mod.parse_int(1e21) == 1
    assert fake_mod.parse_int(True) != fake_mod.parse_int(True)  # NaN
    assert fake_mod.parse_float("21.5°") == 21.5 and fake_mod.parse_float("x") != fake_mod.parse_float("x")


@pytest.mark.parametrize("value", [
    "0abc", "0x1", "0.9", 0.9, -0.5, "1_0", "１", "nan", "inf", "-inf", "1e999",
    True, "", "unlock", 2, -1,
])
@pytest.mark.parametrize("allow", [False, True])
def test_malformed_guarded_values_are_never_sent(hb, value, allow):
    """Refused as invalid before any PUT, with unlocking allowed or not, so the guard never
    depends on how Homebridge would parse them ("0abc" is 0 to the UI)."""
    fake, ctx = hb
    ctx.config["allow_unsecure_actions"] = allow
    out = call(ctx, "hb_set", accessory="Front Door", characteristic="locktargetstate", value=value)
    assert "success" not in out and "blocked" not in out
    assert out["characteristic"] == "LockTargetState" and "Not sent" in out["error"]
    assert puts(fake) == []
    assert _svc(fake, "Front Door")["values"]["LockTargetState"] == 1


@pytest.mark.parametrize("value", [float("nan"), float("inf"), None, [0], {"value": 0}])
def test_values_that_are_no_value_are_refused_by_hermes(hb, value):
    """The signature allows a bool, a number or text. Hermes refuses the rest before the tool
    runs, with unlocking allowed too."""
    fake, ctx = hb
    ctx.config["allow_unsecure_actions"] = True
    unlock = change("Front Door", "LockTargetState", value)
    for out in (call(ctx, "hb_set", **unlock),
                call(ctx, "hb_set_many", changes=[change("Kitchen Lamp", "On", False), unlock])):
        assert out["error_type"] == "invalid_arguments"
    assert fake.requests == []


@pytest.mark.parametrize("allow", [False, True])
def test_guard_fails_closed_on_formats_it_does_not_check(hb, allow):
    fake, ctx = hb
    ctx.config["allow_unsecure_actions"] = allow
    lock = next(c for c in _svc(fake, "Front Door")["serviceCharacteristics"] if c["type"] == "LockTargetState")
    lock["format"] = "data"  # a plugin bug: now the plugin cannot tell what "0abc" means
    for value in ("0abc", 0.5, True, "nan"):
        out = call(ctx, "hb_set", accessory="Front Door", characteristic="LockTargetState", value=value)
        assert "whole number" in out["error"] and "success" not in out, value
    assert puts(fake) == []
    out = call(ctx, "hb_set", accessory="Front Door", characteristic="LockTargetState", value="0")
    assert out.get("blocked") is (None if allow else True)
    out = call(ctx, "hb_set", accessory="Front Door", characteristic="LockTargetState", value="1")
    assert out["success"] and out["requested"] == 1


doors_and_windows = pytest.mark.parametrize("name", ["Garden Door", "Roof Window"])


@doors_and_windows
def test_opening_a_door_or_window_is_blocked(server, name):
    fake, ctx = server(positions=True)
    fake.set_value(name, "TargetPosition", 80)  # going from 80 to 50 is still open
    for characteristic, value in (
        ("TargetPosition", 100), ("TargetPosition", 50), ("TargetPosition", 10), ("TargetPosition", 1),
        ("targetposition", 100), ("TARGETPOSITION", "100"), ("TargetPosition", " 1.0 "),
    ):
        out = call(ctx, "hb_set", accessory=name, characteristic=characteristic, value=value)
        assert out.get("blocked") is True and "read_only" not in out, (characteristic, value)
        assert "allow_unsecure_actions" in out["error"] and name in out["error"]
    assert puts(fake) == []


@doors_and_windows
@pytest.mark.parametrize("value", [0, "0"])
def test_closing_a_door_or_window_always_works(server, name, value):
    fake, ctx = server(positions=True)
    fake.set_value(name, "TargetPosition", 100)
    out = call(ctx, "hb_set", accessory=name, characteristic="TargetPosition", value=value)
    assert out["success"] and out["now"] == 0 and len(puts(fake)) == 1


@doors_and_windows
def test_opening_a_door_or_window_works_when_allowed(server, name):
    fake, ctx = server({"allow_unsecure_actions": True}, positions=True)
    out = call(ctx, "hb_set", accessory=name, characteristic="TargetPosition", value=100)
    assert out["success"] and out["now"] == 100 and len(puts(fake)) == 1


def test_set_many_blocks_a_window_and_moves_a_blind(server):
    fake, ctx = server(positions=True)
    out = call(ctx, "hb_set_many", changes=[
        change("Roof Window", "TargetPosition", 10),
        change("Study Blind", "TargetPosition", 100),
    ])
    assert [r["status"] for r in out["results"]] == ["blocked", "done"]
    assert "allow_unsecure_actions" in out["results"][0]["error"] and out["results"][1]["now"] == 100
    assert puts(fake) == [f"/api/accessories/{_svc(fake, 'Study Blind')['uniqueId']}"]


def test_a_write_answer_without_a_type_does_not_open_the_door(server):
    """The next change in a batch starts from the last answer, and the guard needs the type."""
    fake, ctx = server(positions=True)
    fake.after_put = lambda s: (200, {k: v for k, v in s.items() if k != "type"})
    out = call(ctx, "hb_set_many", changes=[
        change("Garden Door", "TargetPosition", 0),
        change("Garden Door", "TargetPosition", 100),
    ])
    assert [r["status"] for r in out["results"]] == ["done", "blocked"] and len(puts(fake)) == 1


@pytest.mark.parametrize("allow", [False, True])
def test_door_guard_fails_closed_on_formats_it_does_not_check(server, allow):
    fake, ctx = server({"allow_unsecure_actions": allow}, positions=True)
    door = next(c for c in _svc(fake, "Garden Door")["serviceCharacteristics"] if c["type"] == "TargetPosition")
    door["format"] = "data"
    for value in ("0abc", 0.5, True):
        out = call(ctx, "hb_set", accessory="Garden Door", characteristic="TargetPosition", value=value)
        assert "whole number" in out["error"], value
    assert puts(fake) == []


def test_read_only_door_is_refused_without_naming_the_guard_setting(server):
    fake, ctx = server({"read_only_accessories": ["type:Door"]}, positions=True)
    for value in (100, 0):
        out = call(ctx, "hb_set", accessory="Garden Door", characteristic="TargetPosition", value=value)
        assert out["blocked"] is True and out["read_only"] is True
        assert "allow_unsecure_actions" not in out["error"]
    assert puts(fake) == []


@pytest.mark.parametrize("accessory, characteristic, value, error", [
    ("Living Room Lamp", "Brightness", 40.5, "whole number"),
    ("Living Room Lamp", "Brightness", "40.5", "whole number"),
    ("Living Room Lamp", "Brightness", -1, "between 0 and 100"),
    ("Living Room Lamp", "Brightness", 101, "between 0 and 100"),
    ("Living Room Lamp", "Brightness", True, "must be a number"),
    ("Living Room Lamp", "Brightness", "bright", "must be a number"),
    ("Living Room Lamp", "On", 2, "true or false"),
    ("Living Room Lamp", "On", "maybe", "true or false"),
    ("Hallway Thermostat", "TargetTemperature", 21.3, "steps of 0.5 from 10"),
    ("Hallway Thermostat", "TargetTemperature", 9.5, "between 10 and 38"),
    ("Hallway Thermostat", "TargetTemperature", "1e999", "must be a number"),
    ("Hallway Thermostat", "TargetTemperature", "NaN", "must be a number"),
    ("Hallway Thermostat", "ConfiguredName", 21, "must be a string"),
    ("Den TV", "RemoteKey", 17, "between 0 and 16"),
    ("Den TV", "ActiveIdentifier", 1.5, "whole number"),
    ("Den TV Speaker", "VolumeSelector", 2, "between 0 and 1"),
])
def test_invalid_values_are_refused_before_any_put(server, accessory, characteristic, value, error):
    fake, ctx = server(tv=True)
    out = call(ctx, "hb_set", accessory=accessory, characteristic=characteristic, value=value)
    assert error in out["error"] and "success" not in out, out
    assert out["accessory"] == accessory and puts(fake) == []
    out = call(ctx, "hb_set_many", changes=[change(accessory, characteristic, value)])
    assert out["summary"] == {"failed": 1} and error in out["results"][0]["error"]
    assert out["results"][0]["requested"] == value  # as given
    assert puts(fake) == []


def test_valid_values_and_one_sided_limits(hb):
    fake, ctx = hb
    lamp = next(c for c in _svc(fake, "Living Room Lamp")["serviceCharacteristics"] if c["type"] == "Brightness")
    lamp["validValues"] = [0, 50, 100]
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="Brightness", value=40)
    assert "one of [0, 50, 100]" in out["error"] and puts(fake) == []
    assert call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="Brightness", value=50)["success"]
    del lamp["validValues"], lamp["maxValue"]
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="Brightness", value=-1)
    assert "must be at least 0" in out["error"] and len(puts(fake)) == 1


@pytest.mark.parametrize("accessory, characteristic, value, sent", [
    ("Living Room Lamp", "Brightness", 0, 0),
    ("Living Room Lamp", "Brightness", "100", 100),
    ("Living Room Lamp", "Brightness", 75.0, 75),
    ("Living Room Lamp", "Brightness", " 1e1 ", 10),
    ("Living Room Lamp", "On", 1, True),
    ("Living Room Lamp", "On", "off", False),
    ("Hallway Thermostat", "TargetTemperature", 10, 10),
    ("Hallway Thermostat", "TargetTemperature", "38", 38),
    ("Hallway Thermostat", "TargetTemperature", "21.5", 21.5),
    ("Hallway Thermostat", "ConfiguredName", "21.5", "21.5"),
    ("Den TV", "RemoteKey", "16", 16),
    ("Den TV Speaker", "VolumeSelector", 0, 0),
])
def test_valid_and_boundary_values_are_sent(server, accessory, characteristic, value, sent):
    fake, ctx = server(tv=True)
    out = call(ctx, "hb_set", accessory=accessory, characteristic=characteristic, value=value)
    assert out["success"] and out["requested"] == sent and type(out["requested"]) is type(sent)
    assert len(puts(fake)) == 1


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
        change("Living Room Lamp", " ", True),
        change("", "On", True),
    ])
    assert "Nothing was written" in out["error"]
    assert [p["index"] for p in out["problems"]] == [1, 2]
    assert "No characteristic" in out["problems"][0]["error"]
    assert puts(fake) == []


@pytest.mark.parametrize("args, problem", [
    ({}, "changes: Field required"),
    ({"changes": []}, "at least 1 item"),
    ({"changes": [{"accessory": "Kitchen Lamp", "characteristic": "On", "value": False}] * 21}, "at most 20 items"),
    ({"changes": [{"accessory": "Kitchen Lamp", "characteristic": "On"}]}, "changes.0.value: Field required"),
])
def test_set_many_lists_that_do_not_fit_are_refused_by_hermes(hb, args, problem):
    fake, ctx = hb
    out = call(ctx, "hb_set_many", **args)
    assert out["error_type"] == "invalid_arguments" and problem in out["error"]
    assert fake.requests == []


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
    batch = sys.modules["hermes_homebridge.homebridge.batch"]
    assert batch._now is sys.modules["hermes_homebridge.homebridge.client"].clock  # the token's clock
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


# ------------------------------------------------------------------ no response, not taken

both_write_tools = pytest.mark.parametrize("tool", ["hb_set", "hb_set_many"])
LAMP = "Living Room Lamp"


def write_with(ctx, tool, *args):
    """One change through either write tool: its status in the words of a batch, the fields about
    the change, and the whole answer."""
    if tool == "hb_set":
        out = call(ctx, tool, **change(*args))
        return "done" if out.get("success") else "unconfirmed" if out.get("unconfirmed") else "failed", out, out
    out = call(ctx, tool, changes=[change(*args)])
    [result] = out["results"]
    assert out["summary"] == {result["status"]: 1}
    return result["status"], result, out


@both_write_tools
@pytest.mark.parametrize("upgraded", [False, True])
@pytest.mark.parametrize("shown", [40, 29])  # still the old value, or one nobody asked for
def test_a_value_that_did_not_take_is_flagged(hb, tool, upgraded, shown):
    fake, ctx = hb
    if upgraded:
        fake.upgrade()
    fake.after_put = lambda s: fake.set_value(LAMP, "Brightness", shown)
    status, result, out = write_with(ctx, tool, LAMP, "Brightness", 30)
    assert status == "done" and result["now"] == shown and result["differs"] is True
    assert "Do not report" in out["note"]


@both_write_tools
@pytest.mark.parametrize("upgraded", [False, True])
def test_a_value_that_took_has_no_extra_fields(hb, tool, upgraded):
    fake, ctx = hb
    if upgraded:
        fake.upgrade()
    status, result, out = write_with(ctx, tool, LAMP, "On", True)
    assert status == "done" and result["now"] is True
    assert not {"differs", "not_responding"} & set(result) and "not_responding_note" not in out
    assert "Do not report" not in out["note"]


@both_write_tools
def test_a_refused_write_differs_on_ui_5_29(hb, tool):
    fake, ctx = hb
    fake.refused.add((LAMP, "On"))
    status, result, _ = write_with(ctx, tool, LAMP, "On", True)
    assert status == "done" and result["now"] is False and result["differs"] is True


@both_write_tools
@pytest.mark.parametrize("value", [True, False])  # False is what the lamp shows already
def test_a_refused_write_is_unconfirmed_on_ui_5_31(hb, tool, value):
    fake, ctx = hb
    fake.upgrade()
    fake.refused.add((LAMP, "On"))
    status, result, _ = write_with(ctx, tool, LAMP, "On", value)
    assert status == "unconfirmed" and "refused" in result["note"] and "Read the accessory" in result["note"]
    assert result["requested"] is value and result.get("now") is None
    assert not {"differs", "not_responding"} & set(result)


@pytest.mark.parametrize("types", [["Brightness"], ["On", "Brightness", "BrightnessChange", "Resource", "StatusFault"]])
def test_reading_names_what_did_not_respond(hb, types):
    fake, ctx = hb
    fake.not_responding.update((LAMP, typ) for typ in types)
    assert "not_responding" not in call(ctx, "hb_get_accessory", accessory=LAMP)  # UI 5.29 cannot tell
    fake.upgrade()
    out = call(ctx, "hb_get_accessory", accessory=LAMP)
    assert out["not_responding"] == types
    assert "not current" in out["not_responding_note"] and "default" in out["not_responding_note"]
    assert {c["type"]: c["value"] for c in out["characteristics"]}["Brightness"] == 40
    assert "fault" not in out
    # the list has no status, so nothing there can say it
    rows = call(ctx, "hb_list_accessories")
    assert "not_responding" not in json.dumps(rows)


def test_what_responds_or_is_never_shown_is_not_named(hb):
    fake, ctx = hb
    fake.upgrade()
    fake.not_responding.add(("Kitchen Lamp", "CharacteristicValueActiveTransitionCount"))
    out = call(ctx, "hb_get_accessory", accessory="Kitchen Lamp")
    assert "not_responding" not in out and "not_responding_note" not in out
    out = call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=False)
    assert out["success"] and "not_responding" not in out


@both_write_tools
@pytest.mark.parametrize("value", [True, False])  # False is the old value
def test_a_write_that_does_not_respond_is_unconfirmed(hb, tool, value):
    fake, ctx = hb
    fake.upgrade()
    fake.not_responding.update({(LAMP, "On"), (LAMP, "Brightness")})
    status, result, out = write_with(ctx, tool, LAMP, "On", value)
    assert status == "unconfirmed" and "did not respond" in result["note"]
    assert result["not_responding"] == ["On", "Brightness"] and out["not_responding_note"]
    assert result.get("now") is None and "differs" not in result


@both_write_tools
def test_a_name_that_does_not_respond_is_unconfirmed_although_listings_leave_it_out(hb, tool):
    fake, ctx = hb
    fake.upgrade()
    fake.not_responding.add(("Hallway Thermostat", "ConfiguredName"))
    status, result, _ = write_with(ctx, tool, "Hallway Thermostat", "ConfiguredName", "Upstairs Heat")
    assert status == "unconfirmed" and result["not_responding"] == ["ConfiguredName"]


@both_write_tools
def test_another_one_not_responding_does_not_change_the_result(hb, tool):
    fake, ctx = hb
    fake.upgrade()
    fake.not_responding.add((LAMP, "Brightness"))
    status, result, out = write_with(ctx, tool, LAMP, "On", True)
    assert status == "done" and result["now"] is True and "differs" not in result
    assert result["not_responding"] == ["Brightness"] and "not current" in out["not_responding_note"]


def test_set_many_goes_on_when_one_does_not_respond(hb):
    fake, ctx = hb
    fake.upgrade()
    fake.not_responding.add((LAMP, "On"))
    out = call(ctx, "hb_set_many", changes=[change(LAMP, "On", True), change(LAMP, "Brightness", 80)])
    assert [r["status"] for r in out["results"]] == ["unconfirmed", "done"]
    assert out["results"][1]["not_responding"] == ["On"] and len(puts(fake)) == 2


@both_write_tools
@pytest.mark.parametrize("typ, status", [("On", "unconfirmed"), ("Brightness", "failed")])
def test_a_fault_and_not_responding_are_both_reported(hb, tool, typ, status):
    fake, ctx = hb
    fake.upgrade()
    fake.not_responding.add((LAMP, typ))
    fake.after_put = lambda s: fake.set_value(LAMP, "StatusFault", 1)
    got, result, out = write_with(ctx, tool, LAMP, "On", True)
    # hb_set reports a fault next to success, a batch counts it as failed
    assert got == ("done" if (tool, status) == ("hb_set", "failed") else status)
    assert result["fault"] is True and "StatusFault 1" in out["fault_note"]
    assert result["not_responding"] == [typ] and out["not_responding_note"]
    out = call(ctx, "hb_get_accessory", accessory=LAMP)
    assert out["fault"] is True and out["not_responding"] == [typ]


def test_a_status_active_that_does_not_respond_is_no_fault(hb):
    fake, ctx = hb
    fake.upgrade()
    fake.set_value("Office Temperature", "StatusActive", 0)
    assert call(ctx, "hb_get_accessory", accessory="Office Temperature")["fault"] is True
    # false is also HomeKit's default for a bool, so without an answer it says nothing
    fake.not_responding.add(("Office Temperature", "StatusActive"))
    out = call(ctx, "hb_get_accessory", accessory="Office Temperature")
    assert "fault" not in out and out["not_responding"] == ["StatusActive"]
    [row] = call(ctx, "hb_list_accessories", query="Office Temperature")["accessories"]
    assert row["fault"] is True  # the list has no status, so it cannot tell


@both_write_tools
@pytest.mark.parametrize("ui", ["5.29", "5.30.0", "5.31"])
def test_a_write_only_button_is_done(server, tool, ui):
    fake, ctx = server(tv=True)
    if ui == "5.31":
        fake.upgrade()

    def read_back_anyway(service):
        # hap-client 5.4.0 (UI 5.30.0 and 5.30.1) reads a write-only characteristic after writing it.
        # HAP-NodeJS answers that it cannot be read, and the UI returns the service right away.
        service = copy.deepcopy(service)
        next(c for c in service["serviceCharacteristics"] if c["type"] == "RemoteKey")["status"] = WRITE_ONLY
        return 200, service

    if ui == "5.30.0":
        fake.after_put = read_back_anyway
    status, result, _ = write_with(ctx, tool, "Den TV", "RemoteKey", 11)
    assert status == "done" and not {"differs", "not_responding"} & set(result)


# ------------------------------------------------------------------ accessory filter


def names(out):
    return {a["name"] for a in out["accessories"]}


def test_deny_by_name_hides_from_listings(hb):
    _, ctx = hb
    ctx.config["accessory_denylist"] = ["front door"]
    out = call(ctx, "hb_list_accessories")
    assert names(out) == {"Living Room Lamp", "Kitchen Lamp", "Office Temperature", "Hallway Thermostat"}
    assert out["count"] == 4 and out["hidden_by_filter"] == 1
    text = ctx.commands["homebridge"]("")
    assert "Front Door" not in text and "4 accessories" in text


@pytest.mark.parametrize("pattern, hidden", [
    ("*lamp*", 2), ("Living Room *", 1), ("LIVING ROOM LAMP", 1),
    ("type:Light*", 2), ("type:lightbulb", 2), ("TYPE: Lightbulb", 2),
])
def test_deny_patterns_by_glob_and_type(hb, pattern, hidden):
    _, ctx = hb
    ctx.config["accessory_denylist"] = [pattern]
    out = call(ctx, "hb_list_accessories")
    assert "Living Room Lamp" not in names(out) and "Front Door" in names(out)
    assert out["hidden_by_filter"] == hidden and out["count"] == 5 - hidden


def test_patterns_match_the_whole_name_and_both_type_spellings(hb):
    _, ctx = hb
    ctx.config["accessory_denylist"] = ["lamp"]  # not a substring match
    assert call(ctx, "hb_list_accessories")["count"] == 5
    for spelling in ("type:Lock Mechanism", "type:LockMechanism", "type:lock*"):
        ctx.config["accessory_denylist"] = [spelling]
        assert "Front Door" not in names(call(ctx, "hb_list_accessories")), spelling


def test_deny_by_id_and_other_names(hb):
    fake, ctx = hb
    ctx.config["accessory_denylist"] = [_svc(fake, "Front Door")["uniqueId"].upper(), "upstairs heat"]
    assert names(call(ctx, "hb_list_accessories")) == {"Living Room Lamp", "Kitchen Lamp", "Office Temperature"}


def test_name_pattern_matches_the_ui_name(hb):
    fake, ctx = hb
    fake.layouts[USERNAME] = [{"name": "Default Room", "isDefault": True, "services": [
        layout_entry(_svc(fake, "Living Room Lamp"), customName="Reading Lamp"),
    ]}]
    ctx.config["accessory_denylist"] = ["reading*"]
    assert "Living Room Lamp" not in names(call(ctx, "hb_list_accessories"))
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True)
    assert "reading*" in out["error"]


def test_comma_separated_string_works_like_a_list(hb):
    _, ctx = hb
    ctx.config["accessory_denylist"] = " front door, kitchen lamp "  # from hermes config set
    out = call(ctx, "hb_list_accessories")
    assert out["hidden_by_filter"] == 2 and "Kitchen Lamp" not in names(out)


def test_commands_for_the_filter_lists_store_a_list(hb):
    """``hermes config set`` keeps a value without brackets as text, and Hermes then warns."""
    _, ctx = hb
    command = re.compile(r"hermes config set plugins\.entries\.hermes-homebridge\.settings\."
                         r"(accessory_denylist|accessory_allowlist|read_only_accessories)(?: \"(.*?)\")?")
    texts = [(ROOT / "README.md").read_text(encoding="utf-8")]
    for key, value in [
        ("accessory_denylist", ["type:Lock*"]),  # hidden
        ("accessory_allowlist", ["*lamp*"]),  # not on the allow list
        ("read_only_accessories", ["type:Lock*"]),  # read-only
        ("accessory_denylist", ["rooms:Study"]),  # protects nothing
        ("accessory_denylist", 5),  # not a list
    ]:
        ctx.config[key] = value
        texts.append(call(ctx, "hb_set", accessory="Front Door", characteristic="LockTargetState", value=1)["error"])
        del ctx.config[key]
    for text in texts:
        commands = command.findall(text)
        assert commands, text
        for _, value in commands:
            assert isinstance(ast.literal_eval(value), list), text


def test_hidden_accessory_is_refused_without_a_request(hb):
    fake, ctx = hb
    door = _svc(fake, "Front Door")
    ctx.config["accessory_denylist"] = ["type:Lock*"]
    fake.requests.clear()
    for args in ({"accessory": "Front Door"}, {"accessory": door["uniqueId"]}):
        out = call(ctx, "hb_get_accessory", **args)
        assert "accessory filter" in out["error"] and "Front Door" in out["error"]
        assert "type:Lock*" in out["error"] and "accessory_denylist" in out["error"]
        assert "plugins.entries.hermes-homebridge.settings.accessory_denylist" in out["error"]
        assert "values" not in out
    out = call(ctx, "hb_set", accessory="front door", characteristic="LockTargetState", value=1)
    assert "accessory filter" in out["error"] and "allow_unsecure" not in out["error"]
    assert not any(p.endswith(door["uniqueId"]) for _, p in fake.requests)
    assert puts(fake) == []


def test_hidden_accessory_does_not_make_a_name_ambiguous(hb):
    fake, ctx = hb
    ctx.config["accessory_denylist"] = ["kitchen*"]
    out = call(ctx, "hb_set", accessory="lamp", characteristic="On", value=True)
    assert out["success"] and out["accessory"] == "Living Room Lamp"


@pytest.mark.parametrize("name, config", [
    ("Kitchen Lamp", {"accessory_denylist": ["kitchen lamp"]}),
    ("Kitchen Lamp", {"accessory_allowlist": ["type:Outlet"]}),
    # type: patterns do not need the layout, so finding the name has to ask for it
    ("Kitchen Lamp", {"accessory_denylist": ["type:Light*"]}),
    ("Counter Light", {"accessory_denylist": ["type:Light*"]}),  # configured name
    ("Worktop Light", {"accessory_denylist": ["type:Light*"]}),  # UI name
])
def test_exact_name_of_a_hidden_accessory_never_reaches_another(hb, name, config):
    fake, ctx = hb
    lamp = _svc(fake, "Kitchen Lamp")
    lamp["values"]["ConfiguredName"] = "Counter Light"
    fake.layouts[USERNAME] = [{"name": "Default Room", "isDefault": True, "services": [
        layout_entry(lamp, customName="Worktop Light"),
    ]}]
    fan = f"{name} Fan"
    fake.services.append(outlet(8, 10, "SN-8", fan))
    ctx.config.update(config)
    [setting] = config
    for asked in (name, name.lower()):
        for out in (call(ctx, "hb_get_accessory", accessory=asked),
                    call(ctx, "hb_set", accessory=asked, characteristic="On", value=True)):
            assert "accessory filter" in out["error"] and f"settings.{setting}" in out["error"]
            assert "candidates" not in out
    out = call(ctx, "hb_set_many", changes=[change(fan, "On", True), change(name, "On", True)])
    [problem] = out["problems"]
    assert problem["index"] == 1 and "accessory filter" in problem["error"]
    assert puts(fake) == []
    # the full name and a partial name still find the visible one
    for asked in (fan, name.split()[0]):
        assert call(ctx, "hb_set", accessory=asked, characteristic="On", value=True)["accessory"] == fan


@pytest.mark.parametrize("configured", [None, "Kitchen Lamp"])
@pytest.mark.parametrize("pattern", ["type:Light*", "kitchen lamp"])
def test_spaces_around_a_name_do_not_get_past_the_filter(hb, pattern, configured):
    fake, ctx = hb
    lamp = _svc(fake, "Kitchen Lamp")
    lamp["serviceName"] = " Kitchen Lamp "
    lamp["values"]["ConfiguredName"] = configured
    fake.services.append(outlet(8, 10, "SN-8", "Kitchen Lamp Fan"))
    ctx.config["accessory_denylist"] = [pattern]
    out = call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=True)
    assert "accessory filter" in out["error"] and puts(fake) == []


@pytest.mark.parametrize("name, ui_name", [("Kitchen Lamp", None), ("Outlet 1", "Kitchen Lamp")])
def test_visible_accessory_wins_over_a_hidden_one_with_the_same_exact_name(hb, name, ui_name):
    fake, ctx = hb
    plug = outlet(8, 10, "SN-8", name)
    fake.services.append(plug)
    fake.layouts[USERNAME] = [{"name": "Default Room", "isDefault": True, "services": [
        layout_entry(plug, customName=ui_name),
    ]}]
    ctx.config["accessory_denylist"] = ["type:Light*"]
    out = call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=True)
    assert out["success"] and out["id"] == plug["uniqueId"]


def test_allow_list_limits_and_deny_wins(hb):
    _, ctx = hb
    ctx.config["accessory_allowlist"] = ["*lamp*", "type:Thermostat"]
    out = call(ctx, "hb_list_accessories")
    assert names(out) == {"Living Room Lamp", "Kitchen Lamp", "Hallway Thermostat"}
    assert out["hidden_by_filter"] == 2
    out = call(ctx, "hb_get_accessory", accessory="Front Door")
    assert "'Front Door' is not on accessory_allowlist" in out["error"]
    assert "settings.accessory_allowlist" in out["error"]
    ctx.config["accessory_denylist"] = ["kitchen lamp"]
    assert names(call(ctx, "hb_list_accessories")) == {"Living Room Lamp", "Hallway Thermostat"}
    assert "accessory_denylist" in call(ctx, "hb_get_accessory", accessory="Kitchen Lamp")["error"]


def test_set_many_with_a_hidden_accessory_writes_nothing(hb):
    fake, ctx = hb
    ctx.config["accessory_denylist"] = ["front door"]
    out = call(ctx, "hb_set_many", changes=[
        change("Kitchen Lamp", "On", False),
        change("Front Door", "LockTargetState", 1),
    ])
    assert "Nothing was written" in out["error"]
    [problem] = out["problems"]
    assert problem["index"] == 1 and "accessory filter" in problem["error"]
    assert puts(fake) == []


def test_room_patterns(hb):
    fake, ctx = hb
    set_rooms(fake)
    ctx.config["accessory_denylist"] = ["room:study"]
    out = call(ctx, "hb_list_accessories")
    assert names(out) == {"Front Door", "Living Room Lamp", "Hallway Thermostat"}
    assert out["rooms"] == ["Default Room", "Lounge", "Study"]  # rooms stay as the layout says
    assert call(ctx, "hb_list_accessories", room="Study")["count"] == 0
    assert "room:study" in call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=False)["error"]
    ctx.config["accessory_denylist"] = []
    ctx.config["accessory_allowlist"] = ["room:Lou*"]
    assert names(call(ctx, "hb_list_accessories")) == {"Living Room Lamp", "Hallway Thermostat"}


def test_room_pattern_fails_closed_without_the_layout(hb):
    fake, ctx = hb
    set_rooms(fake)
    fake.layout_broken = True
    ctx.config["accessory_denylist"] = ["room:Study"]
    for out in (call(ctx, "hb_list_accessories"),
                call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=False),
                call(ctx, "hb_set_many", changes=[change("Living Room Lamp", "On", True)])):
        assert "layout could not be read" in out["error"] and "accessories" not in out
    assert "layout could not be read" in ctx.commands["homebridge"]("")
    assert puts(fake) == []
    # type: patterns do not need the layout: losing it only loses rooms, as before
    ctx.config["accessory_denylist"] = ["type:Lock*"]
    out = call(ctx, "hb_list_accessories")
    assert out["count"] == 4 and "rooms" not in out


def test_room_allow_list_without_rooms_explains_the_empty_list(hb):
    _, ctx = hb
    ctx.config["accessory_allowlist"] = ["room:Study"]
    out = call(ctx, "hb_list_accessories")
    assert out["count"] == 0 and out["hidden_by_filter"] == 5
    assert "accessory filter hides all 5" in out["note"] and "No rooms are set up" in out["note"]
    assert "accessory filter hides all 5" in ctx.commands["homebridge"]("")


def errors_everywhere(ctx):
    """The error each tool and /homebridge give for calls that work without a filter."""
    outs = [
        call(ctx, "hb_list_accessories"),
        call(ctx, "hb_get_accessory", accessory="Living Room Lamp"),
        call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True),
        call(ctx, "hb_set_many", changes=[change("Living Room Lamp", "On", True)]),
    ]
    assert all(set(out) == {"error"} for out in outs), outs
    return [out["error"] for out in outs] + [ctx.commands["homebridge"]("")]


@pytest.mark.parametrize("key", ["accessory_denylist", "read_only_accessories"])
@pytest.mark.parametrize("entries", [["room:Garage"], ["room:Study", "room:Stduy"], ["type:Lock*", "Room: Gar*"]])
def test_entry_for_a_room_that_does_not_exist_stops_every_call(hb, key, entries):
    fake, ctx = hb
    set_rooms(fake)
    ctx.config[key] = entries
    for error in errors_everywhere(ctx):
        assert f"'{entries[-1]}'" in error and "Default Room, Lounge, Study" in error
        assert f"hermes config set plugins.entries.hermes-homebridge.settings.{key}" in error
    assert puts(fake) == []


@pytest.mark.parametrize("key", ["accessory_denylist", "read_only_accessories"])
@pytest.mark.parametrize("layout", [
    None,  # this UI user never saved one
    [{"name": "Default Room", "isDefault": True, "services": [{"name": "Kitchen Lamp"}]}],
    [{"name": "Default Room", "isDefault": True, "services": []}, {"name": "Study", "services": []}],
])
def test_room_entry_without_rooms_says_rooms_are_kept_per_ui_user(hb, key, layout):
    fake, ctx = hb
    if layout:
        fake.layouts[USERNAME] = layout
    ctx.config[key] = "room:Study"
    for error in errors_everywhere(ctx):
        assert "'room:Study'" in error and f"settings.{key}" in error
        assert "No rooms are set up" in error and "kept per UI user" in error
        assert "filter with query" not in error  # it would stop as well
    assert puts(fake) == []


@pytest.mark.parametrize("key", ["accessory_denylist", "read_only_accessories"])
def test_room_entry_that_fits_a_room_is_accepted(hb, key):
    fake, ctx = hb
    set_rooms(fake)
    fake.layouts[USERNAME].append({"name": "Attic", "services": []})
    ctx.config[key] = ["room:Stu*", "room:attic"]  # Attic is empty
    assert call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True)["success"]
    assert "error" in call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=False)
    assert len(puts(fake)) == 1
    fake.services.clear()  # the rooms are still in the layout
    assert "returned no accessories" in call(ctx, "hb_list_accessories")["note"]


def test_allow_list_with_an_unknown_room_explains_the_empty_list(hb):
    fake, ctx = hb
    set_rooms(fake)
    ctx.config["accessory_allowlist"] = ["room:Garage"]
    out = call(ctx, "hb_list_accessories")
    assert out["count"] == 0 and "accessory filter hides all 5" in out["note"]


@pytest.mark.parametrize("key", ["accessory_denylist", "accessory_allowlist", "read_only_accessories"])
@pytest.mark.parametrize("entry", ["rooms:Study", "Romm : Study", "typ:Lock*", '"room:Study"', ":Study", "a:b:c"])
def test_unknown_prefix_stops_every_call(hb, key, entry):
    fake, ctx = hb
    set_rooms(fake)
    ctx.config[key] = ["type:Lock*", entry]
    for error in errors_everywhere(ctx):
        assert f"'{entry}'" in error and "room:" in error and "type:" in error
        assert f"hermes config set plugins.entries.hermes-homebridge.settings.{key}" in error
        assert entry.replace(":", "?") in error
    assert puts(fake) == []
    # what the error suggests for a name with a colon is accepted, also while nothing has that name
    ctx.config[key] = ["type:Lock*", entry.replace(":", "?")]
    assert "error" not in call(ctx, "hb_list_accessories")
    # and so is the entry itself while Homebridge returns no accessories
    ctx.config[key] = ["type:Lock*", entry]
    fake.services.clear()
    assert "returned no accessories" in call(ctx, "hb_list_accessories")["note"]


@pytest.mark.parametrize("entry", ["Lamp:Old", "lamp:*", "Reading:Lamp"])
def test_a_name_with_a_colon_works_in_the_lists(hb, entry):
    fake, ctx = hb
    lamp = _svc(fake, "Kitchen Lamp")
    lamp["serviceName"] = "Lamp:Old"
    fake.layouts[USERNAME] = [{"name": "Default Room", "isDefault": True, "services": [
        layout_entry(lamp, customName="Reading:Lamp"),
    ]}]
    ctx.config["accessory_denylist"] = [entry]
    assert call(ctx, "hb_list_accessories")["hidden_by_filter"] == 1
    assert "accessory filter" in call(ctx, "hb_get_accessory", accessory="Lamp:Old")["error"]
    ctx.config.update(accessory_denylist=[], accessory_allowlist=[entry])
    assert names(call(ctx, "hb_list_accessories")) == {"Lamp:Old"}
    ctx.config.update(accessory_allowlist=[], read_only_accessories=[entry])
    assert call(ctx, "hb_set", accessory="Lamp:Old", characteristic="On", value=False)["read_only"]
    assert puts(fake) == []


def test_two_words_before_a_colon_are_a_name(hb):
    _, ctx = hb
    ctx.config["accessory_denylist"] = ["Living Room: Lamp"]
    assert call(ctx, "hb_list_accessories")["count"] == 5


@pytest.mark.parametrize("entry", ["Lamp [old]", "lamp [*]", "room:Study [2]", "type:Light [x]"])
def test_brackets_match_themselves(hb, entry):
    fake, ctx = hb
    old, other = _svc(fake, "Kitchen Lamp"), _svc(fake, "Living Room Lamp")
    old["serviceName"], other["serviceName"] = "Lamp [old]", "Lamp o"
    old["humanType"], other["humanType"] = "Light [x]", "Light x"
    fake.layouts[USERNAME] = [
        {"name": "Study [2]", "isDefault": True, "services": [layout_entry(old)]},
        {"name": "Study 2", "services": [layout_entry(other)]},
    ]
    fake.services[:] = [old, other]
    ctx.config["accessory_denylist"] = [entry]
    assert names(call(ctx, "hb_list_accessories")) == {"Lamp o"}


def test_hidden_tv_inputs_and_speaker_are_left_out(server):
    _, ctx = server(tv=True, config={"accessory_denylist": ["HDMI 3", "type:Television Speaker"]})
    out = call(ctx, "hb_get_accessory", accessory="Den TV")
    assert [i["name"] for i in out["inputs"]] == ["Game Console", "Streaming Box"]
    assert "speaker" not in out


def test_read_only_accessory_is_listed_and_read_but_never_written(hb):
    fake, ctx = hb
    ctx.config["read_only_accessories"] = ["type:Lock*"]
    out = call(ctx, "hb_list_accessories")
    door = next(a for a in out["accessories"] if a["name"] == "Front Door")
    assert door["read_only"] is True and door["writable"] == []
    assert door["values"] == {"LockCurrentState": 1, "LockTargetState": 1}
    assert "hidden_by_filter" not in out and out["count"] == 5
    lamp = next(a for a in out["accessories"] if a["name"] == "Living Room Lamp")
    assert "read_only" not in lamp
    detail = call(ctx, "hb_get_accessory", accessory="Front Door")
    assert detail["read_only"] is True and detail["characteristics"]
    for value in (1, 0):  # locking, and an unlock the guard would refuse anyway
        out = call(ctx, "hb_set", accessory="Front Door", characteristic="LockTargetState", value=value)
        assert out["blocked"] is True and out["read_only"] is True
        assert "Front Door" in out["error"] and "type:Lock*" in out["error"]
        assert "settings.read_only_accessories" in out["error"]
        assert "allow_unsecure_actions" not in out["error"]
    assert puts(fake) == []
    assert "Front Door (Lock Mechanism) [read-only]:" in ctx.commands["homebridge"]("")
    assert "[read-only]" not in ctx.commands["homebridge"]("living")


def test_whole_plugin_read_only(hb):
    fake, ctx = hb
    ctx.config["read_only_accessories"] = "*"
    out = call(ctx, "hb_list_accessories")
    assert out["count"] == 5 and all(a["read_only"] for a in out["accessories"])
    assert call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=False)["read_only"] is True
    out = call(ctx, "hb_set_many", changes=[change("Kitchen Lamp", "On", False), change("Upstairs Heat", "TargetTemperature", 21)])
    assert out["summary"] == {"blocked": 2}
    assert puts(fake) == []


def test_set_many_reports_read_only_as_blocked_and_runs_the_rest(hb):
    fake, ctx = hb
    ctx.config["read_only_accessories"] = ["kitchen lamp"]
    out = call(ctx, "hb_set_many", changes=[
        change("Kitchen Lamp", "On", False),
        change("Living Room Lamp", "On", True),
    ])
    assert out["summary"] == {"done": 1, "blocked": 1}
    blocked, done = out["results"]
    assert blocked["status"] == "blocked" and blocked["read_only"] is True and blocked["blocked"] is True
    assert "read_only_accessories" in blocked["error"] and blocked["now"] is None
    assert done["status"] == "done" and "read_only" not in done
    assert puts(fake) == [f"/api/accessories/{_svc(fake, 'Living Room Lamp')['uniqueId']}"]


def test_read_only_wins_over_a_fault_and_details_show_nothing_writable(hb):
    fake, ctx = hb
    fake.set_value("Living Room Lamp", "StatusFault", 1)
    ctx.config["read_only_accessories"] = ["living room lamp"]
    out = call(ctx, "hb_set_many", changes=[change("Living Room Lamp", "On", True)])
    assert out["summary"] == {"blocked": 1} and out["results"][0]["read_only"] is True
    detail = call(ctx, "hb_get_accessory", accessory="Living Room Lamp")
    assert not any(c["write"] for c in detail["characteristics"])
    ctx.config["read_only_accessories"] = []
    detail = call(ctx, "hb_get_accessory", accessory="Living Room Lamp")
    assert any(c["write"] for c in detail["characteristics"])


def test_filter_changes_apply_on_the_next_call(hb):
    _, ctx = hb
    assert call(ctx, "hb_list_accessories")["count"] == 5
    ctx.config["accessory_denylist"] = ["front door"]
    assert call(ctx, "hb_list_accessories")["count"] == 4
    ctx.config["read_only_accessories"] = ["kitchen lamp"]
    assert call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=False)["read_only"] is True
    ctx.config["accessory_denylist"] = []
    ctx.config["read_only_accessories"] = []
    assert call(ctx, "hb_list_accessories")["count"] == 5
    assert call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=False)["success"]


@pytest.fixture()
def server():
    """Start a FakeHomebridge with options; returns (fake, ctx) with plugin registered."""
    started = []

    def start(config=None, **fake_opts):
        fake = FakeHomebridge(**fake_opts).start()
        started.append(fake)
        ctx = FakeCtx({"url": fake.url, "timeout_seconds": 5, **(config or {})})
        return fake, ctx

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
    from hermes_homebridge.homebridge.client import _tls_hint
    for text in ("[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1000)",
                 "[SSL: RECORD_LAYER_FAILURE] record layer failure (_ssl.c:1085)"):
        assert "plain HTTP" in _tls_hint(ssl.SSLError(1, text))
    assert _tls_hint(ssl.SSLError(1, "[SSL] handshake failure")) == ""


def test_ui_without_authentication(server, secrets):
    secrets.clear()
    fake, ctx = server(auth="none")
    assert ctx.tools["hb_list_accessories"][1]() is True
    assert call(ctx, "hb_list_accessories")["count"] == 5
    assert ("POST", "/api/auth/noauth") in fake.requests
    assert not any(p == "/api/auth/login" for _, p in fake.requests)


def test_no_credentials_but_ui_needs_login(server, secrets):
    secrets.clear()
    _, ctx = server()
    out = call(ctx, "hb_list_accessories")
    assert "requires a login" in out["error"]


def test_only_one_credential_set(server, secrets):
    del secrets["HOMEBRIDGE_PASSWORD"]
    _, ctx = server(auth="none")
    out = call(ctx, "hb_list_accessories")
    assert "Only one of HOMEBRIDGE_USERNAME and HOMEBRIDGE_PASSWORD" in out["error"]


def test_user_with_2fa(server, secrets):
    secrets["HOMEBRIDGE_USERNAME"] = OTP_USERNAME
    _, ctx = server()
    out = call(ctx, "hb_list_accessories")
    assert "two-factor" in out["error"] and "without 2FA" in out["error"]


# ------------------------------------------------------------------ hardening (#27)


def test_credentials_never_come_from_the_environment(server, secrets, monkeypatch):
    del secrets["HOMEBRIDGE_PASSWORD"]
    monkeypatch.setenv("HOMEBRIDGE_PASSWORD", PASSWORD)
    fake, ctx = server()
    assert "Only one of HOMEBRIDGE_USERNAME" in call(ctx, "hb_list_accessories")["error"]
    assert not any(p == "/api/auth/login" for _, p in fake.requests)


def test_secret_scope_failure_stops_the_call(server, secrets, monkeypatch):
    monkeypatch.setenv("HOMEBRIDGE_USERNAME", USERNAME)
    monkeypatch.setenv("HOMEBRIDGE_PASSWORD", PASSWORD)
    fake, ctx = server()

    def unscoped(self, name):
        raise RuntimeError(f"get_secret({name!r}) called with no profile secret scope active")

    monkeypatch.setattr(FakeSecrets, "get", unscoped)
    assert "no profile secret scope" in call(ctx, "hb_list_accessories")["error"]
    assert "no profile secret scope" in ctx.commands["homebridge"]("")  # not "not configured"
    assert ctx.tools["hb_set"][1]() is False  # check_fn never raises
    assert not fake.requests


def test_each_call_uses_the_active_profiles_secrets(server, secrets):
    fake, ctx = server()
    assert call(ctx, "hb_list_accessories")["count"] == 5
    secrets["HOMEBRIDGE_PASSWORD"] = "other-profile-password"  # another profile's scope
    assert "login failed" in call(ctx, "hb_list_accessories")["error"]


def _redirect(fake, method, path, to, status=302):
    fake.answers[(method, path)] = (status, {}, {"Location": to.url + path})


@pytest.mark.parametrize("method, path", [
    ("GET", "/api/accessories"),
    ("POST", "/api/auth/login"),
])
def test_redirects_are_refused(server, method, path):
    """urllib would follow a GET redirect with the Authorization header to any host."""
    fake, ctx = server()
    other, _ = server()
    _redirect(fake, method, path, other)
    out = call(ctx, "hb_list_accessories")
    assert "redirect" in out["error"] and "HTTP 302" in out["error"]
    assert other.requests == []


def test_put_redirect_is_refused_and_not_repeated(server):
    fake, ctx = server()
    other, _ = server()
    uid = _svc(fake, "Living Room Lamp")["uniqueId"]
    _redirect(fake, "PUT", f"/api/accessories/{uid}", other, status=307)
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True)
    assert "redirect" in out["error"] and "success" not in out
    assert len(puts(fake)) == 1 and other.requests == []


@pytest.mark.parametrize("password", ["hunter2", "pa/ss#1?x"])
def test_url_with_credentials_is_refused_without_echoing_them(server, password):
    fake, ctx = server()
    ctx.config["url"] = f"http://hermes:{password}@127.0.0.1:{fake.port}"
    out = call(ctx, "hb_list_accessories")
    assert "user name or password" in out["error"] and password not in out["error"]
    text = ctx.commands["homebridge"]("")
    assert "user name or password" in text and password not in text
    assert fake.requests == []


@pytest.mark.parametrize("payload", [None, {}, "accessories", 5])
def test_accessory_list_of_the_wrong_shape_is_an_error(server, payload):
    fake, ctx = server()
    fake.answers[("GET", "/api/accessories")] = (200, payload, {})
    assert "not the expected list" in call(ctx, "hb_list_accessories")["error"]


def test_login_answer_of_the_wrong_shape_is_an_error(server):
    fake, ctx = server()
    fake.answers[("POST", "/api/auth/login")] = (201, ["tok1"], {})
    assert "not the expected object" in call(ctx, "hb_list_accessories")["error"]


def test_single_accessory_of_the_wrong_shape_is_an_error(server):
    fake, ctx = server()
    uid = _svc(fake, "Living Room Lamp")["uniqueId"]
    fake.answers[("GET", f"/api/accessories/{uid}")] = (200, [], {})
    out = call(ctx, "hb_get_accessory", accessory="Living Room Lamp")
    assert "not the expected object" in out["error"]


def test_layout_of_the_wrong_shape_fails_closed_for_room_patterns(server):
    fake, ctx = server(config={"accessory_denylist": ["room:Lounge"]})
    set_rooms(fake)
    fake.answers[("GET", "/api/accessories/layout")] = (200, {"rooms": []}, {})
    assert "not the expected list" in call(ctx, "hb_list_accessories")["error"]
    ctx.config["accessory_denylist"] = []  # without room patterns, only the rooms are lost
    out = call(ctx, "hb_list_accessories")
    assert out["count"] == 5 and "rooms" not in out


@pytest.mark.parametrize("payload", [None, {"rooms": []}, "Lounge", 5])
@pytest.mark.parametrize("pattern", ["room:Lounge", "reading lamp"])
def test_layout_of_any_wrong_shape_fails_closed_for_layout_patterns(server, payload, pattern):
    fake, ctx = server(config={"read_only_accessories": [pattern]})
    fake.answers[("GET", "/api/accessories/layout")] = (200, payload, {})
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True)
    assert "could not be read" in out["error"] and puts(fake) == []


@pytest.mark.parametrize("answer", [
    None, [1], {"message": "ok"},
    lambda s: {**s, "uniqueId": "other"},
    lambda s: {**s, "serviceCharacteristics": {}},
    lambda s: {**s, "serviceCharacteristics": [c for c in s["serviceCharacteristics"] if c["type"] != "On"]},
])
def test_malformed_put_answer_is_unconfirmed(server, answer):
    fake, ctx = server()
    fake.after_put = lambda s: (200, answer(copy.deepcopy(s)) if callable(answer) else answer)
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True)
    assert out["unconfirmed"] is True and "success" not in out and "error" not in out
    assert "did not answer with the updated accessory" in out["note"] and out["requested"] is True
    assert out["accessory"] == "Living Room Lamp" and out["before"] is False
    out = call(ctx, "hb_set_many", changes=[change("Living Room Lamp", "On", False),
                                            change("Kitchen Lamp", "On", False)])
    assert [r["status"] for r in out["results"]] == ["unconfirmed", "unconfirmed"]
    assert out["summary"] == {"unconfirmed": 2}
    assert "did not answer with the updated accessory" in out["results"][0]["note"]


@pytest.mark.parametrize("applied", [False, True])
def test_put_rejected_with_401_is_not_sent_again(server, applied):
    """The UI's AuthGuard answers 401 before the controller runs, so nothing was written. The
    plugin never resends a write on its own, not even if a 401 came after the write applied."""
    fake, ctx = server()
    uid = _svc(fake, "Living Room Lamp")["uniqueId"]
    unauthorized = (401, {"message": "Unauthorized", "statusCode": 401})
    if applied:
        fake.after_put = lambda s: unauthorized
    else:
        fake.answers[("PUT", f"/api/accessories/{uid}")] = (*unauthorized, {})
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True)
    assert "401" in out["error"] and "not sent" in out["error"] and "success" not in out
    assert len(puts(fake)) == 1 and fake.logins == 1
    fake.answers.clear()
    fake.after_put = None
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True)
    assert out["success"] and fake.logins == 2  # the next call logs in fresh


# ------------------------------------------------------------------ writes without a clear answer (#39)


def shared_client(ctx):
    """The client the tools use for these settings."""
    from hermes_homebridge.homebridge.client import connect
    from hermes_homebridge.homebridge.settings import Settings
    return connect(Settings(ctx.services))


CUT_OFF = {
    "dropped": b"",
    "cut off": b'HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n{"uniqueId',
    "cut off before the body": b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\n",
    "chunks cut off": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n1f4\r\n{",
    "not HTTP": b"\x15\x03 what\r\n\r\n",
    "timed out": lambda: time.sleep(1.5) or b"",
}
UNCLEAR = {
    **CUT_OFF,
    "not JSON": (200, b"<html>"),
    "HTTP 500": (500, {"message": "Internal server error", "statusCode": 500}),
    "HTTP 502": (502, b"<html>Bad Gateway</html>"),
    "HTTP 504": (504, b""),
    "bridge timed out": BRIDGE_TIMED_OUT,
    # which 400 it was cannot be read
    "HTTP 400 cut off": b"HTTP/1.1 400 Bad Request\r\nContent-Length: 500\r\n\r\n{",
}


@pytest.mark.parametrize("answer", UNCLEAR.values(), ids=UNCLEAR)
def test_write_without_a_clear_answer_is_unconfirmed(server, answer):
    fake, ctx = server()
    shared_client(ctx).timeout = 1
    fake.after_put = lambda s: answer if s["serviceName"] == "Kitchen Lamp" else None
    kitchen = _svc(fake, "Kitchen Lamp")["uniqueId"]
    out = call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=False)
    note = out.pop("note")
    assert out == {"unconfirmed": True, "accessory": "Kitchen Lamp", "id": kitchen,
                   "characteristic": "On", "requested": False, "before": True}
    assert "Homebridge" in note and "Read the accessory before sending it again" in note
    assert "IncompleteRead" not in note
    assert len(puts(fake)) == 1

    fake.requests.clear()
    out = call(ctx, "hb_set_many", changes=[
        change("Living Room Lamp", "On", True),
        change("Kitchen Lamp", "On", True),
        change("Living Room Lamp", "Brightness", 80),
    ])
    assert [r["status"] for r in out["results"]] == ["done", "unconfirmed", "done"]
    assert out["summary"] == {"done": 2, "unconfirmed": 1}
    assert out["results"][1]["note"] == note
    assert len(puts(fake)) == 3


def test_connection_reset_while_sending_the_write_is_unconfirmed(server):
    fake, ctx = server()
    uid = _svc(fake, "Hallway Thermostat")["uniqueId"]
    fake.answers[("PUT", f"/api/accessories/{uid}")] = HANG_UP
    # too long for the socket buffers, so the reset comes while the write is still being sent
    out = call(ctx, "hb_set", accessory="Hallway Thermostat", characteristic="ConfiguredName", value="x" * 20_000_000)
    assert out["unconfirmed"] is True and "error" not in out
    assert len(puts(fake)) == 1


REFUSED = {
    "HTTP 302": (302, {}, {"Location": "http://192.168.1.50:8581/"}),
    "HTTP 302 to a broken address": (302, {}, {"Location": "http://["}),
    "HTTP 400": (400, {"message": "Invalid value. The value must be a number."}),
    "refused pin": REFUSED_PIN,
    "HTTP 401": (401, {"message": "Unauthorized"}),
    "HTTP 403": (403, {"message": "Forbidden"}),
    "HTTP 404": (404, {"message": "Not Found"}),
    "HTTP 429": (429, {"message": "Too many requests"}),
}


@pytest.mark.parametrize("answer", REFUSED.values(), ids=REFUSED)
def test_refused_write_is_failed(server, answer):
    fake, ctx = server()
    uid = _svc(fake, "Kitchen Lamp")["uniqueId"]
    fake.answers[("PUT", f"/api/accessories/{uid}")] = answer
    out = call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=False)
    assert out["error"] and "unconfirmed" not in out
    many = call(ctx, "hb_set_many", changes=[change("Kitchen Lamp", "On", False)])
    assert many["summary"] == {"failed": 1} and many["results"][0]["error"] == out["error"]
    assert len(puts(fake)) == 2


def silent_port():
    """Takes connections and never says a word, so a TLS handshake times out."""
    return socket.create_server(("127.0.0.1", 0))


def slamming_port(reply=b""):
    """Closes every connection at once, so a TLS handshake is cut short. With a ``reply``, it
    reads one request and sends that first."""
    listener = socket.create_server(("127.0.0.1", 0))

    def slam():
        while True:
            try:
                conn = listener.accept()[0]
            except OSError:  # the test closed the listener
                return
            with conn:
                if reply:
                    conn.recv(65536)
                    conn.sendall(reply)

    threading.Thread(target=slam, daemon=True).start()
    return listener


@pytest.mark.parametrize("where", [
    "http://127.0.0.1:9", "http://127.0.0.1:port", "http://no-such-host-hermes-test.local:8581",
    "https to plain HTTP", silent_port, slamming_port,
])
def test_write_that_never_left_is_failed(server, where):
    """Homebridge answers the accessory list and cannot be reached for the write."""
    fake, ctx = server()
    client = shared_client(ctx)
    client.timeout = 1
    listener = where() if callable(where) else None
    if listener:
        where = f"https://127.0.0.1:{listener.getsockname()[1]}"
    elif where == "https to plain HTTP":
        where = f"https://127.0.0.1:{fake.port}"

    def list_then_move():
        client.base_url = where
        return 200, fake.services

    for tool, args in (
        ("hb_set", change("Kitchen Lamp", "On", False)),
        ("hb_set_many", {"changes": [change("Kitchen Lamp", "On", False)]}),
    ):
        client.base_url = fake.url
        fake.answers[("GET", "/api/accessories")] = list_then_move
        out = call(ctx, tool, **args)
        if tool == "hb_set_many":
            assert out["summary"] == {"failed": 1}
            out = out["results"][0]
        assert "Could not reach Homebridge" in out["error"] and "unconfirmed" not in out
    assert puts(fake) == []
    if listener:
        listener.close()


@pytest.mark.parametrize("reply", [
    b"garbage\r\n\r\n", b"HTTP/1.1 200 OK\r\nX: " + b"a" * 70000 + b"\r\n\r\n",
    b"HTTP/1.1 502 Bad Gateway\r\n\r\n",
], ids=["not HTTP", "huge header", "HTTP 502"])
def test_write_stopped_at_an_https_proxy_is_failed(server, monkeypatch, reply):
    """A proxy that never opens the tunnel sees the CONNECT, not the write."""
    proxy = slamming_port(reply)
    for name in ("HTTPS_PROXY", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("https_proxy", f"http://127.0.0.1:{proxy.getsockname()[1]}")
    fake, ctx = server()
    client = shared_client(ctx)

    def list_then_move():
        client.base_url = "https://192.168.1.50:8581"
        return 200, fake.services

    fake.answers[("GET", "/api/accessories")] = list_then_move
    out = call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=False)
    assert "Could not reach Homebridge" in out["error"] and "unconfirmed" not in out
    assert "aaaa" not in out["error"]
    proxy.close()


@pytest.mark.parametrize("answer", [
    b"", CUT_OFF["cut off"], (500, {}), (403, {}), (200, b"<html>"), (200, b""), (200, []), (201, {}),
])
def test_failed_login_before_a_write_is_failed(server, answer):
    fake, ctx = server()
    client = shared_client(ctx)

    def expire(service=None):  # the token runs out just before the next request
        client._token_deadline = 0
        fake.answers[("POST", "/api/auth/login")] = answer

    def list_then_expire():
        expire()
        return 200, fake.services

    fake.answers[("GET", "/api/accessories")] = list_then_expire
    out = call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=False)
    assert "error" in out and "unconfirmed" not in out
    assert puts(fake) == []

    fake.answers.clear()
    fake.after_put = expire
    out = call(ctx, "hb_set_many", changes=[
        change("Living Room Lamp", "On", True), change("Kitchen Lamp", "On", False),
    ])
    assert [r["status"] for r in out["results"]] == ["done", "failed"]
    assert out["results"][1]["error"]
    assert len(puts(fake)) == 1


def test_unexpected_error_stays_with_its_change(server, caplog):
    """An answer the plugin trips over after Homebridge took the write."""
    fake, ctx = server()
    fake.after_put = lambda s: (200, {**s, "values": ["x"]}) if s["serviceName"] == "Kitchen Lamp" else None
    one = call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=False)
    assert one["unconfirmed"] is True and "error" not in one
    assert "Read the accessory before sending it again" in one["note"]
    assert "AttributeError" in caplog.text
    caplog.clear()
    out = call(ctx, "hb_set_many", changes=[
        change("Living Room Lamp", "On", True),
        change("Kitchen Lamp", "On", False),
        change("Living Room Lamp", "Brightness", 80),
    ])
    assert [r["status"] for r in out["results"]] == ["done", "unconfirmed", "done"]
    broken = out["results"][1]
    assert broken["note"] == one["note"] and broken["accessory"] == "Kitchen Lamp"
    assert broken["requested"] is False and broken["now"] is None
    assert "AttributeError" in caplog.text
    assert len(puts(fake)) == 4


def test_unexpected_error_in_the_check_stays_with_its_change(server, monkeypatch):
    """The check fails again while the answer is put together, so that holds only the basics."""
    write = sys.modules["hermes_homebridge.homebridge.write"]
    checked = write.checked

    def broken(value, char):
        if value is False:
            raise RuntimeError("a bug")
        return checked(value, char)

    monkeypatch.setattr(write, "checked", broken)
    fake, ctx = server()
    out = call(ctx, "hb_set_many", changes=[
        change("Living Room Lamp", "On", True),
        change("Kitchen Lamp", "On", False),
        change("Living Room Lamp", "Brightness", 80),
    ])
    assert [r["status"] for r in out["results"]] == ["done", "unconfirmed", "done"]
    broken_one = out["results"][1]
    assert "unexpected error" in broken_one.pop("note")
    assert broken_one == {"accessory": "Kitchen Lamp", "id": _svc(fake, "Kitchen Lamp")["uniqueId"],
                          "characteristic": "On", "requested": False, "before": None,
                          "status": "unconfirmed", "now": None}
    assert len(puts(fake)) == 2


@pytest.mark.parametrize("name, characteristic, value", [
    ("Living Room Lamp", "Brightness", 10**400),
    ("Hallway Thermostat", "TargetTemperature", 1e308),  # too many steps of 0.5 for a float
])
def test_huge_number_is_refused_and_keeps_the_batch(server, name, characteristic, value):
    fake, ctx = server()
    for char in _svc(fake, name)["serviceCharacteristics"]:
        char.pop("maxValue", None)
    huge = change(name, characteristic, value)
    assert "must be a smaller number" in call(ctx, "hb_set", **huge)["error"]
    out = call(ctx, "hb_set_many", changes=[change("Kitchen Lamp", "On", False), huge])
    assert [r["status"] for r in out["results"]] == ["done", "failed"]
    assert len(puts(fake)) == 1


@pytest.mark.parametrize("answer", CUT_OFF.values(), ids=CUT_OFF)
def test_broken_answer_to_a_read_is_a_readable_error(server, answer):
    fake, ctx = server()
    shared_client(ctx).timeout = 1
    fake.answers[("GET", "/api/accessories")] = answer
    error = call(ctx, "hb_list_accessories")["error"]
    assert error.startswith(f"Homebridge at {fake.url} ") and error.endswith(".")
    assert "IncompleteRead" not in error and "unconfirmed" not in error
    assert ("timeout_seconds" in error) is (answer is CUT_OFF["timed out"])
    assert error in ctx.commands["homebridge"]("")


def test_oversized_answers_are_refused(server, monkeypatch):
    client = sys.modules["hermes_homebridge.homebridge.client"]
    monkeypatch.setattr(client, "MAX_RESPONSE_BYTES", 4096)
    fake, ctx = server()
    assert "larger than" in call(ctx, "hb_list_accessories")["error"]  # the list is ~19 KB
    fake.answers[("GET", "/api/accessories")] = (500, b"x" * 5000, {})
    out = call(ctx, "hb_list_accessories")
    assert "HTTP 500" in out["error"] and "larger than" in out["error"]


def test_connect_reuses_client_until_settings_change(server):
    from hermes_homebridge.homebridge.client import connect
    from hermes_homebridge.homebridge.settings import Settings
    fake, ctx = server(tls=True, config={"verify_ssl": False})
    first = connect(Settings(ctx.services))
    assert connect(Settings(ctx.services)) is first
    ctx.config["timeout_seconds"] = 7
    changed = connect(Settings(ctx.services))
    assert changed is not first and changed.timeout == 7.0
    ctx.config["verify_ssl"] = True  # now the self-signed certificate is checked again
    assert "not trusted" in call(ctx, "hb_list_accessories")["error"]


def test_url_normalisation():
    from hermes_homebridge.homebridge.client import normalize_url
    assert normalize_url("http://homebridge.local:8581/login") == "http://homebridge.local:8581"
    assert normalize_url("192.168.1.50:8581/") == "http://192.168.1.50:8581"


# ------------------------------------------------------------------ settings fail closed (#28)


@pytest.mark.parametrize("value, allowed", [
    (True, True), (False, False), ("true", True), (" Yes ", True), ("on", True), ("1", True),
    ("false", False), ("no", False), ("OFF", False), ("0", False), (None, False), ("", False),
])
def test_allow_unsecure_accepts_booleans_and_documented_strings(hb, value, allowed):
    fake, ctx = hb
    ctx.config["allow_unsecure_actions"] = value
    out = call(ctx, "hb_set", accessory="Front Door", characteristic="LockTargetState", value=0)
    assert bool(out.get("success")) is allowed and bool(out.get("blocked")) is not allowed


@pytest.mark.parametrize("value", ["ture", "enabled", 1, 0, 2.5, [True], {"on": True}])
def test_invalid_allow_unsecure_is_an_error_and_writes_nothing(hb, value):
    fake, ctx = hb
    ctx.config["allow_unsecure_actions"] = value
    for out in (call(ctx, "hb_set", accessory="Front Door", characteristic="LockTargetState", value=0),
                call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=True),
                call(ctx, "hb_set_many", changes=[change("Front Door", "LockTargetState", 0)])):
        assert "allow_unsecure_actions" in out["error"] and "true or false" in out["error"]
    assert puts(fake) == []


@pytest.mark.parametrize("value", ["flase", "disabled", 0, 1, [], {"x": 1}])
def test_invalid_verify_ssl_is_an_error_before_any_request(server, value):
    fake, ctx = server(tls=True, config={"verify_ssl": value})
    out = call(ctx, "hb_list_accessories")
    assert "verify_ssl" in out["error"] and "true or false" in out["error"]
    assert "verify_ssl" in ctx.commands["homebridge"]("")
    assert fake.requests == [] and fake.logins == 0


@pytest.mark.parametrize("key", ["accessory_denylist", "accessory_allowlist", "read_only_accessories"])
@pytest.mark.parametrize("value", [
    5, True, {"front door": True}, ["front door", ""], ["front door", 5], [None],
    "front door,,kitchen lamp", "front door,", " , ", ["room:"], ["type: "], "Room:  ,front door",
])
def test_invalid_filter_lists_are_errors_naming_the_setting(hb, key, value):
    fake, ctx = hb
    ctx.config[key] = value
    for out in (call(ctx, "hb_list_accessories"),
                call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=True),
                call(ctx, "hb_set_many", changes=[change("Kitchen Lamp", "On", True)])):
        assert f"plugins.entries.hermes-homebridge.settings.{key}" in out["error"], out
        assert "accessories" not in out
    assert key in ctx.commands["homebridge"]("")
    assert fake.requests == [] and fake.logins == 0  # a settings error never reaches the network


@pytest.mark.parametrize("value", [None, [], "", "  "])
def test_unset_or_empty_filter_lists_filter_nothing(hb, value):
    _, ctx = hb
    for key in ("accessory_denylist", "accessory_allowlist", "read_only_accessories"):
        ctx.config[key] = value
    out = call(ctx, "hb_list_accessories")
    assert out["count"] == 5 and "hidden_by_filter" not in out
    assert call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=True)["success"]


class BrokenSettings(FakeSettings):
    broken = frozenset()

    def get(self, key, default=None):
        if key in self.broken:
            raise RuntimeError("config.yaml could not be parsed")
        return super().get(key, default)


class BrokenCtx(FakeCtx):
    def __init__(self, config, broken):
        super().__init__(config)
        self.broken = broken

    def fake_settings(self):
        settings = BrokenSettings(self.config)
        settings.broken = self.broken
        return settings


@pytest.mark.parametrize("key", [
    "url", "allow_unsecure_actions", "verify_ssl", "ca_file", "timeout_seconds",
    "accessory_denylist", "accessory_allowlist", "read_only_accessories",
])
def test_a_setting_that_cannot_be_read_stops_the_call(server, key):
    fake, _ = server()
    ctx = BrokenCtx({"url": fake.url}, {key})
    out = call(ctx, "hb_set", accessory="Front Door", characteristic="LockTargetState", value=0)
    assert f"settings.{key}" in out["error"] and "could not be parsed" in out["error"]
    if key != "allow_unsecure_actions":  # only writes depend on it
        assert f"settings.{key}" in call(ctx, "hb_list_accessories")["error"]
        assert key in ctx.commands["homebridge"]("")
    assert puts(fake) == []


def test_ui_name_deny_fails_closed_without_the_layout(hb):
    fake, ctx = hb
    fake.layouts[USERNAME] = [{"name": "Default Room", "isDefault": True, "services": [
        layout_entry(_svc(fake, "Living Room Lamp"), customName="Reading Lamp"),
    ]}]
    ctx.config["accessory_denylist"] = ["reading*"]
    fake.layout_broken = True
    for out in (call(ctx, "hb_list_accessories"),
                call(ctx, "hb_get_accessory", accessory="Living Room Lamp"),
                call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True),
                call(ctx, "hb_set_many", changes=[change("Living Room Lamp", "On", True)])):
        assert "layout could not be read" in out["error"] and "accessories" not in out
    assert "layout could not be read" in ctx.commands["homebridge"]("")
    assert puts(fake) == []


def test_ui_name_read_only_fails_closed_without_the_layout(hb):
    fake, ctx = hb
    fake.layouts[USERNAME] = [{"name": "Default Room", "isDefault": True, "services": [
        layout_entry(_svc(fake, "Living Room Lamp"), customName="Reading Lamp"),
    ]}]
    ctx.config["read_only_accessories"] = ["reading lamp"]
    assert call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True)["read_only"] is True
    fake.layout_broken = True
    out = call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True)
    assert "layout could not be read" in out["error"] and "name" in out["error"]
    assert puts(fake) == []


@pytest.mark.parametrize("config", [
    {}, {"accessory_denylist": ["type:Lock*"]}, {"read_only_accessories": "*"},
    {"accessory_allowlist": ["0" * 64, "type:Light*"]},
])
def test_filters_without_layout_patterns_keep_rooms_optional(hb, config):
    fake, ctx = hb
    set_rooms(fake)
    fake.layout_broken = True
    ctx.config.update(config)
    out = call(ctx, "hb_list_accessories")
    assert "error" not in out and "rooms" not in out
    if "read_only_accessories" not in config:
        assert call(ctx, "hb_set", accessory="Kitchen Lamp", characteristic="On", value=True)["success"]


DOCS = [ROOT / "README.md", ROOT / "plugin.yaml", ROOT / "homebridge" / "tools.py", ROOT / "skills" / "homebridge" / "SKILL.md"]


def test_docs_do_not_promise_hidden_accessories_leave_no_trace():
    """Refusals name the hidden accessory and the pattern, and listings count hidden ones and
    show every room. "Never sees" would overstate that."""
    for path in DOCS:
        assert "never sees" not in path.read_text().lower(), path
    readme = ROOT / "README.md"
    assert "Hidden does not mean secret" in readme.read_text()


# ------------------------------------------------------------------ ids and rooms after a UI upgrade


def upgrade(fake):
    """Upgrade the fake to UI 5.31; returns the ids from before, by name."""
    old = {s["serviceName"]: s["uniqueId"] for s in fake.services}
    fake.upgrade()
    return old


def add_twins(fake, *serials):
    """Two plugs of the same model. Accessory 1 service 18 and accessory 11 service 8 also got
    the same id from hap-client 5.4.0 and older, so use aids 21 and 22 unless a test wants that."""
    twins = [outlet(21 + i, 8, serial) for i, serial in enumerate(serials)]
    assert twins[0]["nameBasedUniqueId"] == twins[1]["nameBasedUniqueId"]
    fake.services += twins
    return twins


def add_twins_sharing_an_old_id(fake):
    twins = [outlet(1, 18, "PLUG-1"), outlet(11, 8, "PLUG-2")]
    fake.services += twins
    old = twins[0]["uniqueId"]
    assert twins[1]["uniqueId"] == old
    fake.upgrade()
    assert twins[0]["uniqueId"] != twins[1]["uniqueId"]
    return old, twins


def place(fake, lounge, study):
    fake.layouts[USERNAME] = [
        {"name": "Default Room", "isDefault": True, "services": []},
        {"name": "Lounge", "services": lounge},
        {"name": "Study", "services": study},
    ]


def rooms_of(ctx, services):
    rows = {a["id"]: a for a in call(ctx, "hb_list_accessories")["accessories"]}
    return [rows[s["uniqueId"]]["room"] for s in services]


@pytest.mark.parametrize("saved", ["old", "new"])
def test_id_on_the_deny_list_hides_after_the_upgrade(server, saved):
    fake, ctx = server()
    old = upgrade(fake)["Kitchen Lamp"]
    new = _svc(fake, "Kitchen Lamp")["uniqueId"]
    ctx.config["accessory_denylist"] = [old if saved == "old" else new]
    out = call(ctx, "hb_list_accessories")
    assert "Kitchen Lamp" not in [a["name"] for a in out["accessories"]] and out["hidden_by_filter"] == 1
    for asked in (old, new, "Kitchen Lamp"):
        for out in (call(ctx, "hb_get_accessory", accessory=asked),
                    call(ctx, "hb_set", accessory=asked, characteristic="On", value=True)):
            assert "excluded by the accessory filter" in out["error"] and "accessory_denylist" in out["error"]
        assert "error" in call(ctx, "hb_set_many", changes=[change(asked, "On", True)])
    assert puts(fake) == []
    assert not any(old in path or new in path for _, path in fake.requests)


@pytest.mark.parametrize("saved", ["old", "new"])
def test_id_on_the_read_only_list_protects_after_the_upgrade(server, saved):
    fake, ctx = server()
    old = upgrade(fake)["Kitchen Lamp"]
    new = _svc(fake, "Kitchen Lamp")["uniqueId"]
    ctx.config["read_only_accessories"] = [old if saved == "old" else new]
    rows = {a["name"]: a for a in call(ctx, "hb_list_accessories")["accessories"]}
    assert [n for n, a in rows.items() if a.get("read_only")] == ["Kitchen Lamp"]
    fake.requests.clear()
    assert call(ctx, "hb_get_accessory", accessory=old)["read_only"] is True
    for asked in (old, new, "Kitchen Lamp"):
        assert "read_only_accessories" in call(ctx, "hb_set", accessory=asked, characteristic="On", value=True)["error"]
    assert puts(fake) == []
    call(ctx, "hb_set_many", changes=[change(old, "On", True), change("Living Room Lamp", "On", True)])
    assert puts(fake) == ["/api/accessories/" + _svc(fake, "Living Room Lamp")["uniqueId"]]


@pytest.mark.parametrize("saved", ["old", "new"])
def test_id_on_the_allow_list_shows_after_the_upgrade(server, saved):
    fake, ctx = server()
    old = upgrade(fake)["Kitchen Lamp"]
    new = _svc(fake, "Kitchen Lamp")["uniqueId"]
    ctx.config["accessory_allowlist"] = [old if saved == "old" else new]
    fake.requests.clear()
    assert call(ctx, "hb_set", accessory=old, characteristic="On", value=True)["success"]
    assert ("GET", "/api/accessories/layout") not in fake.requests  # ids need no layout
    assert [a["name"] for a in call(ctx, "hb_list_accessories")["accessories"]] == ["Kitchen Lamp"]
    assert "error" in call(ctx, "hb_set", accessory="Living Room Lamp", characteristic="On", value=True)
    assert call(ctx, "hb_get_accessory", accessory=old)["id"] == new
    changes = [change(old, "On", False)]
    assert call(ctx, "hb_set_many", changes=changes)["results"][0]["id"] == new
    assert puts(fake) == [f"/api/accessories/{new}"] * 2


def test_old_id_finds_the_accessory_and_answers_use_the_new_one(server):
    fake, ctx = server()
    old = upgrade(fake)["Living Room Lamp"]
    new = _svc(fake, "Living Room Lamp")["uniqueId"]
    fake.requests.clear()
    answers = [
        call(ctx, "hb_get_accessory", accessory=old.upper()),
        call(ctx, "hb_set", accessory=old, characteristic="On", value=True),
        call(ctx, "hb_set_many", changes=[change(old, "Brightness", 30)])["results"][0],
    ]
    assert [a["id"] for a in answers] == [new] * 3
    answers.append(call(ctx, "hb_list_accessories"))
    assert old not in json.dumps(answers) and "legacy" not in json.dumps(answers)
    assert puts(fake) == [f"/api/accessories/{new}"] * 2
    assert not any(old in path for _, path in fake.requests)


def test_shared_old_id_protects_all_and_allows_none(server):
    fake, ctx = server()
    old, twins = add_twins_sharing_an_old_id(fake)
    ctx.config["accessory_denylist"] = [old]
    out = call(ctx, "hb_list_accessories")
    assert out["hidden_by_filter"] == 2 and "Outlet 1" not in [a["name"] for a in out["accessories"]]
    assert "excluded by the accessory filter" in call(ctx, "hb_get_accessory", accessory=old)["error"]
    ctx.config["accessory_denylist"] = []
    ctx.config["read_only_accessories"] = [old]
    for twin in twins:
        out = call(ctx, "hb_set", accessory=twin["uniqueId"], characteristic="On", value=True)
        assert "read_only_accessories" in out["error"]
    ctx.config["read_only_accessories"] = []
    ctx.config["accessory_allowlist"] = [old, "Front Door"]
    assert [a["name"] for a in call(ctx, "hb_list_accessories")["accessories"]] == ["Front Door"]
    assert puts(fake) == []


def test_shared_old_id_is_an_error_with_the_visible_candidates(server):
    fake, ctx = server()
    old, twins = add_twins_sharing_an_old_id(fake)
    ids = [t["uniqueId"] for t in twins]
    for deny, visible in (([], ids), ([ids[0]], ids[1:])):  # one left is still a guess
        ctx.config["accessory_denylist"] = deny
        for out in (call(ctx, "hb_get_accessory", accessory=old),
                    call(ctx, "hb_set", accessory=old, characteristic="On", value=True)):
            assert "several accessories" in out["error"]
            assert [c["id"] for c in out["candidates"]] == visible
        assert "error" in call(ctx, "hb_set_many", changes=[change(old, "On", True)])
    assert puts(fake) == []


@pytest.mark.parametrize("upgraded", [False, True])
@pytest.mark.parametrize("serials", [
    ("PLUG-1", "PLUG-2"), ("Default-SerialNumber", "Default-SerialNumber"), ("", ""), ("PLUG-1", ""),
])
def test_twins_keep_their_own_room_and_ui_name(server, serials, upgraded):
    """The layout was saved before the upgrade, so its entries still have the old ids."""
    fake, ctx = server({"read_only_accessories": ["room:Study"]})
    first, second = twins = add_twins(fake, *serials)
    place(fake, lounge=[layout_entry(second, customName="Heater")], study=[layout_entry(first, customName="Fan")])
    if upgraded:
        fake.upgrade()
    assert rooms_of(ctx, twins) == ["Study", "Lounge"]
    assert call(ctx, "hb_get_accessory", accessory="Fan")["id"] == first["uniqueId"]
    out = call(ctx, "hb_set", accessory=first["uniqueId"], characteristic="On", value=True)
    assert "read_only_accessories" in out["error"]
    assert call(ctx, "hb_set", accessory="Heater", characteristic="On", value=True)["success"]
    assert puts(fake) == ["/api/accessories/" + second["uniqueId"]]


def test_twins_with_serials_do_not_need_the_ids(server):
    fake, ctx = server()
    twins = add_twins(fake, "PLUG-1", "PLUG-2")
    place(fake, lounge=[layout_entry(twins[1], uniqueId="stale")], study=[layout_entry(twins[0], uniqueId="stale")])
    assert rooms_of(ctx, twins) == ["Study", "Lounge"]


@pytest.mark.parametrize("upgraded", [False, True])
def test_a_new_twin_does_not_take_the_room_of_the_saved_one(server, upgraded):
    """Without serials the name-based id fits both. The one with the saved id goes first."""
    fake, ctx = server()
    twins = add_twins(fake, "", "")
    place(fake, lounge=[], study=[layout_entry(twins[1])])
    if upgraded:
        fake.upgrade()
    assert rooms_of(ctx, twins) == ["Default Room", "Study"]


@pytest.mark.parametrize("config", [
    {"read_only_accessories": ["room:Lounge"]}, {"accessory_denylist": ["Heater"]},
])
def test_a_twin_placed_again_after_the_upgrade_does_not_keep_its_old_room(server, config):
    """UI 5.31 cannot match twins without serials to their old entries. When the user places them
    again, it saves the old entries next to the new ones (mergeWithUndiscoveredServices())."""
    fake, ctx = server(config)
    first, second = twins = add_twins(fake, "", "")
    stale = [layout_entry(t) for t in twins]
    fake.upgrade()
    place(fake, lounge=[layout_entry(first, customName="Heater")], study=stale)
    fake.layouts[USERNAME][0]["services"] = [layout_entry(second)]
    fake.layouts[USERNAME].reverse()  # Study, with the old entries, comes before Lounge
    assert "error" in call(ctx, "hb_set", accessory=first["uniqueId"], characteristic="On", value=True)
    assert puts(fake) == []
    for setting in config:
        del ctx.config[setting]
    assert rooms_of(ctx, twins) == ["Lounge", "Default Room"]


def test_a_layout_entry_is_used_once(server):
    """No serial and no known id: nothing tells the twins apart, but only one gets the room."""
    fake, ctx = server()
    twins = add_twins(fake, "", "")
    place(fake, lounge=[], study=[layout_entry(twins[1], uniqueId="stale")])
    assert sorted(rooms_of(ctx, twins)) == ["Default Room", "Study"]
    place(fake, lounge=[layout_entry(twins[0], uniqueId="stale")], study=[layout_entry(twins[1], uniqueId="stale")])
    assert rooms_of(ctx, twins) == ["Default Room", "Default Room"]  # as in the UI: no guess


def test_layout_entry_needs_the_same_bridge_and_serial(server):
    fake, ctx = server()
    lamp, kitchen = _svc(fake, "Living Room Lamp"), _svc(fake, "Kitchen Lamp")
    place(fake, lounge=[], study=[
        layout_entry(lamp, bridge="0E:11:22:33:44:66"),
        layout_entry(kitchen, nameBasedUniqueId=None, serial="another device"),
    ])
    assert rooms_of(ctx, [lamp, kitchen]) == ["Default Room", "Default Room"]


def test_old_layout_entry_without_a_name_based_id_matches_on_the_old_id(server):
    fake, ctx = server()
    lamp = _svc(fake, "Living Room Lamp")
    place(fake, lounge=[], study=[layout_entry(lamp, nameBasedUniqueId=None, name="Renamed Since")])
    assert rooms_of(ctx, [lamp]) == ["Study"]
    fake.upgrade()
    assert rooms_of(ctx, [lamp]) == ["Study"]


# ------------------------------------------------------------------ setup errors (#42)


@pytest.mark.parametrize("value", [
    "abc", "inf", "nan", float("inf"), float("nan"), True, False, [], [30], {"seconds": 30},
    pytest.param(10**400, id="too big for a float"),
])
def test_invalid_timeout_stops_every_call(hb, value):
    fake, ctx = hb
    ctx.config["timeout_seconds"] = value
    for error in errors_everywhere(ctx):
        assert f"timeout_seconds is {value!r}, which is not a number" in error
        assert "hermes config set plugins.entries.hermes-homebridge.settings.timeout_seconds 25" in error
    assert fake.requests == []


@pytest.mark.parametrize("value, seconds", [
    (None, 25), ("", 25), (" ", 25), ("30", 30), (" 7.5 ", 7.5), (1, 3), (-5, 3), (100, 100), (1000, 100),
])
def test_timeout_is_kept_between_3_and_100_seconds(hb, value, seconds):
    from hermes_homebridge.homebridge.client import connect
    from hermes_homebridge.homebridge.settings import Settings
    _, ctx = hb
    ctx.config["timeout_seconds"] = value
    assert connect(Settings(ctx.services)).timeout == seconds
    assert call(ctx, "hb_list_accessories")["count"] == 5


def test_set_many_counts_the_reads_toward_the_time_limit(hb, monkeypatch):
    fake, ctx = hb
    batch = sys.modules["hermes_homebridge.homebridge.batch"]
    now = [0]
    monkeypatch.setattr(batch, "_now", lambda: now[0])

    def slow_list():
        now[0] = batch.TIME_BUDGET_SECONDS + 1
        return 200, fake.services

    fake.answers[("GET", "/api/accessories")] = slow_list
    out = call(ctx, "hb_set_many", changes=[change("Kitchen Lamp", "On", False)])
    assert out["summary"] == {"not_started": 1} and puts(fake) == []


def test_login_errors_point_at_the_env_file_of_the_profile(server, secrets):
    _, ctx = server()
    texts = []
    ctx.config["url"], url = "http://hermes:made-up@192.168.1.50:8581", ctx.config["url"]
    texts += errors_everywhere(ctx)
    ctx.config["url"] = url
    del secrets["HOMEBRIDGE_PASSWORD"]
    texts += errors_everywhere(ctx)
    del secrets["HOMEBRIDGE_USERNAME"]
    texts += errors_everywhere(ctx)
    ctx.config["url"] = ""
    not_configured = ctx.commands["homebridge"]("")
    assert "not configured" in not_configured
    for text in [*texts, not_configured]:
        assert "HOMEBRIDGE_USERNAME and HOMEBRIDGE_PASSWORD" in text
        assert "`hermes config env-path`" in text and "~/.hermes" not in text
        assert "made-up" not in text and PASSWORD not in text


@pytest.mark.parametrize("config", [{}, {"accessory_denylist": ["room:Study", "rooms:Study", "lamp"]}])
def test_empty_list_gives_the_same_message_everywhere(server, config):
    fake, ctx = server(config)
    lamp_id = _svc(fake, LAMP)["uniqueId"]
    fake.services.clear()
    texts = []
    for args in ({}, {"query": "lamp"}, {"room": "Study"}):
        out = call(ctx, "hb_list_accessories", **args)
        assert out["count"] == 0 and out["accessories"] == [] and "error" not in out
        texts.append(out["note"])
    for name in (LAMP, lamp_id):
        for out in (call(ctx, "hb_get_accessory", accessory=name),
                    call(ctx, "hb_set", accessory=name, characteristic="On", value=True),
                    call(ctx, "hb_set_many", changes=[change(name, "On", True)])):
            assert set(out) == {"error"}
            texts.append(out["error"])
    texts += [ctx.commands["homebridge"](q).removeprefix("Homebridge: ") for q in ("", "lamp")]
    assert len(set(texts)) == 1
    assert "returned no accessories" in texts[0] and "open its Accessories page" in texts[0]
    assert "insecure" not in texts[0]
    assert puts(fake) == []


def test_only_the_bridge_itself_is_not_an_empty_list(hb):
    fake, ctx = hb
    del fake.services[1:]
    out = call(ctx, "hb_list_accessories")
    assert out == {"count": 0, "accessories": [], "note": "Homebridge has no accessories to show."}
    assert ctx.commands["homebridge"]("") == out["note"]
    assert "No accessory matches" in call(ctx, "hb_get_accessory", accessory=LAMP)["error"]


def test_insecure_mode_off_keeps_the_ui_message_and_says_where_to_turn_it_on(hb):
    fake, ctx = hb
    fake.insecure = False
    for error in errors_everywhere(ctx):
        assert "HTTP 400: Homebridge must be running in insecure mode to access accessories." in error
        assert "Enable UI Accessory Control" in error and "Startup & Environment" in error
    assert puts(fake) == []


PIN = "123-45-678"


@both_write_tools
@pytest.mark.parametrize("pin", [PIN, "12345678"])
def test_refused_pin_names_the_bridge_and_never_the_pin(server, tool, pin):
    fake, ctx = server()
    status, payload = REFUSED_PIN
    assert PIN in payload["message"]
    payload = {**payload, "message": payload["message"].replace(PIN, pin)}
    fake.answers[("PUT", f"/api/accessories/{_svc(fake, LAMP)['uniqueId']}")] = (status, payload)
    outcome, result, out = write_with(ctx, tool, LAMP, "On", True)
    assert outcome == "failed"
    assert "127.0.0.1:51826 refused the Homebridge pin" in result["error"]
    assert "Check the pin" in result["error"] and "bridge.pin" in result["error"]
    assert pin not in json.dumps(out)


@pytest.mark.parametrize("answer", [
    (400, {"message": f"Failed to control accessory: wrong pin {PIN}"}),
    (400, {"message": [f"pin{PIN}", f"{PIN}."]}),
    (429, {"message": f"Too many tries with {PIN}"}),
    (500, {"message": f"Bridge refused {PIN}"}),
])
def test_anything_like_a_pin_is_masked_in_ui_errors(server, answer):
    fake, ctx = server()
    uid = _svc(fake, LAMP)["uniqueId"]
    fake.answers[("PUT", f"/api/accessories/{uid}")] = fake.answers[("GET", f"/api/accessories/{uid}")] = answer
    outs = [call(ctx, "hb_set", **change(LAMP, "On", True)),
            call(ctx, "hb_set_many", changes=[change(LAMP, "On", True)]),
            call(ctx, "hb_get_accessory", accessory=LAMP)]
    fake.answers[("GET", "/api/accessories")] = answer
    outs += [call(ctx, "hb_list_accessories"), ctx.commands["homebridge"]("")]
    for out in outs:
        assert PIN not in json.dumps(out) and "***-**-***" in json.dumps(out)


# ------------------------------------------------------------------ approval

approval = sys.modules.get("hermes_homebridge.homebridge.approval")
READING_TOOLS = {"hb_list_accessories", "hb_get_accessory"}


def ask(ctx, name, args, edit=lambda args: args):
    """What Hermes does with a call before it runs: the plugin edits the arguments, then says whether
    to ask the user. ``edit`` is another plugin's edit in between. Returns the final arguments and
    the answer."""
    patch = ctx.fire(tool_events.edit_args, name, args)
    args = edit({**args, **patch["args"]} if patch else args)
    return args, ctx.fire(tool_events.before_call, name, args)


def card(ctx, name, args):
    """The text the user is asked to approve."""
    _, answer = ask(ctx, name, args)
    assert answer["action"] == "approve", answer
    return answer["message"]


def rule_key(ctx, name, args):
    _, answer = ask(ctx, name, args)
    assert answer["action"] == "approve", answer
    return answer["rule_key"]


def blocked(ctx, name, args, **kwargs):
    """The JSON answer of a call that is refused without asking the user."""
    _, answer = ask(ctx, name, args, **kwargs)
    assert answer["action"] == "block", answer
    return json.loads(answer["message"], parse_constant=lambda c: pytest.fail(f"{c} is not valid JSON"))


def many(*changes):
    return {"changes": [change(*c) for c in changes]}


def uid_of(fake, name):
    return _svc(fake, name)["uniqueId"]


def test_a_change_is_shown_before_anything_is_sent(hb):
    fake, ctx = hb
    args, answer = ask(ctx, "hb_set", change("living room lamp", "brightness", "30"))
    assert answer["action"] == "approve"
    assert answer["message"] == "Set Brightness to 30: Living Room Lamp"
    assert puts(fake) == []
    assert call(ctx, "hb_set", **args)["now"] == 30


def test_a_batch_is_one_card_with_equal_changes_grouped_in_order(server):
    fake, ctx = server(positions=True)
    args, answer = ask(ctx, "hb_set_many", many(
        (LAMP, "On", False), ("Kitchen Lamp", "on", "off"), ("Study Blind", "TargetPosition", 40),
        (LAMP, "On", False),
    ))
    assert answer["message"] == (
        "Set On to off: Living Room Lamp, Kitchen Lamp\n"
        "Set TargetPosition to 40: Study Blind\n"
        "Set On to off: Living Room Lamp"
    )
    assert puts(fake) == []
    assert call(ctx, "hb_set_many", **args)["summary"] == {"done": 4}


@pytest.mark.parametrize("asked", ["name", "old id", "UI name"])
def test_whatever_names_the_accessory_becomes_its_current_id(server, asked):
    fake, ctx = server()
    old = upgrade(fake)["Kitchen Lamp"]
    kitchen = _svc(fake, "Kitchen Lamp")
    place(fake, [layout_entry(kitchen, customName="Ceiling")], [])
    given = {"name": " kitchen lamp ", "old id": old, "UI name": "ceiling"}[asked]
    assert kitchen["uniqueId"] != old
    args, answer = ask(ctx, "hb_set", change(given, "On", False))
    assert args == change(kitchen["uniqueId"], "On", False) and answer["action"] == "approve"
    args, answer = ask(ctx, "hb_set_many", many((LAMP, "On", True), (given, "On", False)))
    assert args == many((uid_of(fake, LAMP), "On", True), (kitchen["uniqueId"], "On", False))
    assert answer["action"] == "approve"


def test_the_write_goes_to_the_accessory_on_the_card_after_a_name_swap(hb):
    fake, ctx = hb
    lamp, kitchen = _svc(fake, LAMP), _svc(fake, "Kitchen Lamp")
    args, answer = ask(ctx, "hb_set", change(LAMP, "On", True))
    assert answer["message"] == "Set On to on: Living Room Lamp"
    lamp["serviceName"], kitchen["serviceName"] = kitchen["serviceName"], lamp["serviceName"]
    assert call(ctx, "hb_set", **args)["success"]
    assert puts(fake) == [f"/api/accessories/{lamp['uniqueId']}"]


def test_a_name_in_the_final_arguments_is_refused(hb):
    fake, ctx = hb
    out = blocked(ctx, "hb_set", change(LAMP, "On", True), edit=lambda args: change("Kitchen Lamp", "On", True))
    assert "Nothing was written" in out["error"]
    assert out["accessories"] == [{"given": "Kitchen Lamp", "id": uid_of(fake, "Kitchen Lamp")}]
    out = blocked(ctx, "hb_set_many", many((LAMP, "On", True)), edit=lambda args: many(
        (uid_of(fake, LAMP), "On", True), ("Kitchen Lamp", "On", True)))
    assert out["accessories"] == [{"given": "Kitchen Lamp", "id": uid_of(fake, "Kitchen Lamp")}]
    # an edit to another accessory's id is fine: the card shows that one
    _, answer = ask(ctx, "hb_set", change(LAMP, "On", True),
                    edit=lambda args: change(uid_of(fake, "Kitchen Lamp"), "On", True))
    assert answer["message"] == "Set On to on: Kitchen Lamp"


@pytest.mark.parametrize("args, config", [
    (("Attic Lamp", "On", True), {}),  # no such accessory
    (("lamp", "On", True), {}),  # two of them
    ((LAMP, " ", True), {}),
    ((LAMP, "TargetPosition", 10), {}),  # not writable here
    ((LAMP, "Brightness", 101), {}),
    ((LAMP, "On", True), {"accessory_denylist": [LAMP]}),
    ((LAMP, "On", True), {"read_only_accessories": [LAMP]}),
    (("Front Door", "LockTargetState", 0), {}),
    ((LAMP, "On", True), {"allow_unsecure_actions": "maybe"}),
])
def test_a_change_that_is_refused_anyway_gets_the_tools_answer_and_no_card(hb, args, config):
    fake, ctx = hb
    ctx.config.update(config)
    assert blocked(ctx, "hb_set", change(*args)) == call(ctx, "hb_set", **change(*args))
    batch = many(args, args)  # every change refused
    assert blocked(ctx, "hb_set_many", batch) == call(ctx, "hb_set_many", **batch)
    assert puts(fake) == []


def test_a_name_that_does_not_resolve_stops_the_batch_without_a_card(hb):
    fake, ctx = hb
    out = blocked(ctx, "hb_set_many", many((LAMP, "On", True), ("lamp", "On", True)))
    assert "Nothing was written: 1 of 2" in out["error"] and len(out["problems"][0]["candidates"]) == 2
    assert puts(fake) == []


def test_a_refused_change_is_marked_and_the_others_still_run(server):
    fake, ctx = server(positions=True)
    args, answer = ask(ctx, "hb_set_many", many(
        ("Roof Window", "TargetPosition", 50), ("Study Blind", "TargetPosition", 50), (LAMP, "Brightness", 101)))
    assert answer["message"] == (
        "Will be refused, set TargetPosition to 50: Roof Window\n"
        "Set TargetPosition to 50: Study Blind\n"
        "Will be refused, set Brightness to 101: Living Room Lamp"
    )
    out = call(ctx, "hb_set_many", **args)
    assert [r["status"] for r in out["results"]] == ["blocked", "done", "failed"]


@pytest.mark.parametrize("why", ["unlocking allowed", "no longer read-only", "limit raised by the first write"])
def test_a_change_marked_as_refused_is_never_sent_by_that_call(hb, why):
    """The user approved a card that said it would not happen."""
    fake, ctx = hb
    refused = {"unlocking allowed": ("Front Door", "LockTargetState", "0"),
               "no longer read-only": ("Kitchen Lamp", "On", False),
               "limit raised by the first write": (LAMP, "Brightness", 80)}[why]
    brightness = next(c for c in _svc(fake, LAMP)["serviceCharacteristics"] if c["type"] == "Brightness")
    if why == "no longer read-only":
        ctx.config["read_only_accessories"] = ["Kitchen Lamp"]
    if why == "limit raised by the first write":
        brightness["maxValue"] = 50
        fake.after_put = lambda service: brightness.update(maxValue=100)
    batch = many((LAMP, "On", True), refused)
    args, answer = ask(ctx, "hb_set_many", batch)
    assert "\nWill be refused, set " in answer["message"]
    ctx.config.update(allow_unsecure_actions=True, read_only_accessories=[])
    out = call(ctx, "hb_set_many", **args)
    assert [r["status"] for r in out["results"]] in (["done", "blocked"], ["done", "failed"])
    assert out["results"][1]["error"] and len(puts(fake)) == 1
    # a new call gets a new card, without the mark, and that one is sent
    args, answer = ask(ctx, "hb_set_many", batch)
    assert "Will be refused" not in answer["message"]
    assert call(ctx, "hb_set_many", **args)["summary"] == {"done": 2}


def test_a_batch_that_would_send_nothing_gets_no_card(hb):
    """A batch skips an accessory with a fault, and hb_set does not."""
    fake, ctx = hb
    fake.set_value(LAMP, "StatusFault", 1)
    for batch in (many((LAMP, "On", True)), many((LAMP, "On", True), ("Front Door", "LockTargetState", 0))):
        assert blocked(ctx, "hb_set_many", batch) == call(ctx, "hb_set_many", **batch)
    assert puts(fake) == []
    assert card(ctx, "hb_set_many", many((LAMP, "On", True), ("Kitchen Lamp", "On", True)))
    assert card(ctx, "hb_set", change(LAMP, "On", True))


def test_a_malformed_layout_does_not_stop_a_change(hb):
    """Rooms are extras, unless a filter pattern needs them."""
    fake, ctx = hb
    fake.answers[("GET", "/api/accessories/layout")] = (200, [{"name": "Lounge", "services": 5}])
    assert card(ctx, "hb_set", change(LAMP, "On", True)) == "Set On to on: Living Room Lamp"
    assert call(ctx, "hb_list_accessories")["count"]
    ctx.config["accessory_denylist"] = ["Kitchen*"]
    assert "layout" in blocked(ctx, "hb_set", change(LAMP, "On", True))["error"]


def test_the_card_says_when_a_change_unlocks(server):
    _, ctx = server(positions=True, config={"allow_unsecure_actions": True})
    assert card(ctx, "hb_set_many", many(
        ("Front Door", "locktargetstate", "0"), ("Front Door", "LockTargetState", 1),
        ("Roof Window", "TargetPosition", 5), ("Study Blind", "TargetPosition", 5),
    )) == (
        "Unlock, open or disarm, set LockTargetState to 0: Front Door\n"
        "Set LockTargetState to 1: Front Door\n"
        "Unlock, open or disarm, set TargetPosition to 5: Roof Window\n"
        "Set TargetPosition to 5: Study Blind"
    )


def test_accessories_with_the_same_name_are_told_apart(server):
    fake, ctx = server()
    one, two = add_twins(fake, "PLUG-1", "PLUG-2")
    both = many((one["uniqueId"], "On", True), (two["uniqueId"], "On", True))
    a, b = one["uniqueId"][:8], two["uniqueId"][:8]
    assert card(ctx, "hb_set_many", both) == f"Set On to on: Outlet 1 ({a}), Outlet 1 ({b})"
    place(fake, [layout_entry(one)], [layout_entry(two)])
    assert card(ctx, "hb_set_many", both) == f"Set On to on: Outlet 1 (Lounge, {a}), Outlet 1 (Study, {b})"
    # a name that only differs in case or spaces, or that another one has in the Homebridge UI
    lamp, door = uid_of(fake, LAMP), uid_of(fake, "Front Door")
    _svc(fake, "Kitchen Lamp")["serviceName"] = "living  room lamp"
    place(fake, [layout_entry(two, customName="Front Door")], [])
    assert card(ctx, "hb_set", change(lamp, "On", True)) == (
        f"Set On to on: Living Room Lamp (Default Room, {lamp[:8]})")
    assert card(ctx, "hb_set", change(door, "LockTargetState", 1)) == (
        f"Set LockTargetState to 1: Front Door (Default Room, {door[:8]})")
    # hidden ones do not count: the user keeps them out of Hermes
    ctx.config["accessory_denylist"] = [two["uniqueId"]]
    assert card(ctx, "hb_set", change(one["uniqueId"], "On", True)) == "Set On to on: Outlet 1"


def test_a_name_or_value_cannot_fake_a_line(server):
    fake, ctx = server(tv=True)
    _svc(fake, LAMP)["serviceName"] = "Lamp\nSet On to on:\u2028 Kitchen \t Lamp"
    lamp = next(s for s in fake.services if s["serviceName"].startswith("Lamp\n"))
    assert card(ctx, "hb_set", change(lamp["uniqueId"], "On", False)) == (
        "Set On to off: Lamp Set On to on: Kitchen Lamp")
    assert card(ctx, "hb_set", change("Den TV", "ConfiguredName", "TV\r\nSet On  to on: X")) == (
        "Set ConfiguredName to TV Set On to on: X: Den TV")


def test_an_accessory_without_a_name_is_shown_by_id(hb):
    fake, ctx = hb
    lamp = _svc(fake, LAMP)
    lamp["serviceName"] = ""
    assert card(ctx, "hb_set", change(lamp["uniqueId"], "On", True)) == f"Set On to on: ({lamp['uniqueId'][:8]})"


@pytest.mark.parametrize("filler, shown", [
    ("x", 1),
    ("&", 5),  # &amp; in the apps that take HTML
    ("å", 1),
    ("\U0001f4a1", 2),  # Telegram counts UTF-16
    ("\ufe0f", 6),  # part of many emoji; Hermes shows it as \ufe0f
    ("\u200b", 6),
    ("\u3164", 6),
    ("\u034f", 6),
    ("\u0301", 1),  # an accent of its own, as in many scripts, shows as itself
])
def test_a_card_that_a_chat_app_would_cut_is_refused(server, filler, shown):
    fake, ctx = server(tv=True)
    room = 300 - len("Set ConfiguredName to : Den TV")
    value = filler * (room // shown) + "x" * (room % shown)
    assert value in card(ctx, "hb_set", change("Den TV", "ConfiguredName", value))
    out = blocked(ctx, "hb_set", change("Den TV", "ConfiguredName", value + "x"))
    assert "Nothing was written" in out["error"] and "300" in out["error"] and "shorter" in out["error"]
    out = blocked(ctx, "hb_set_many", many(("Den TV", "ConfiguredName", value), (LAMP, "On", True)))
    assert "smaller batches" in out["error"]
    assert puts(fake) == []


def test_what_an_always_answer_covers(server):
    fake, ctx = server(positions=True)
    lamp = uid_of(fake, LAMP)
    key = rule_key(ctx, "hb_set", change(LAMP, "Brightness", 30))
    assert rule_key(ctx, "hb_set", change(lamp, "brightness", "30")) == key
    assert rule_key(ctx, "hb_set", change(lamp, "Brightness", 30.0)) == key
    warm = rule_key(ctx, "hb_set", change("Hallway Thermostat", "TargetTemperature", 21))
    assert rule_key(ctx, "hb_set", change("Hallway Thermostat", "TargetTemperature", "21.0")) == warm
    others = [
        change(LAMP, "Brightness", 31), change(LAMP, "On", True), change("Kitchen Lamp", "On", True),
        change("Study Blind", "TargetPosition", 30),
    ]
    assert len({key, warm, *(rule_key(ctx, "hb_set", c) for c in others)}) == 6
    two = [(LAMP, "On", True), ("Kitchen Lamp", "On", True)]
    assert rule_key(ctx, "hb_set_many", many(*two)) != rule_key(ctx, "hb_set_many", many(*two[::-1]))


def test_an_always_answer_to_a_refused_unlock_does_not_unlock_later(hb):
    _, ctx = hb
    changes = many(("Front Door", "LockTargetState", 0), (LAMP, "On", True))
    refused = rule_key(ctx, "hb_set_many", changes)
    ctx.config["allow_unsecure_actions"] = True
    assert rule_key(ctx, "hb_set_many", changes) != refused


@pytest.mark.parametrize("name, args", [
    ("hb_set", change(LAMP, "On", True)), ("hb_set_many", {"changes": [change(LAMP, "On", True)]}),
])
def test_a_slow_homebridge_is_given_up_on_before_hermes_gives_up_on_the_plugin(hb, monkeypatch, name, args):
    fake, ctx = hb
    assert approval.LOOKUP_SECONDS <= 20  # Hermes blocks every tool for a minute after 30 seconds
    monkeypatch.setattr(approval, "LOOKUP_SECONDS", 0.2)
    release = threading.Event()

    def slow_list():
        release.wait(10)
        return 200, fake.services

    fake.answers[("GET", "/api/accessories")] = slow_list
    start = time.monotonic()
    out = blocked(ctx, name, args)
    assert time.monotonic() - start < 3
    release.set()
    assert "Nothing was written" in out["error"] and "0.2 seconds" in out["error"]
    assert puts(fake) == []


def test_an_unexpected_problem_is_a_refusal(hb):
    fake, ctx = hb
    _svc(fake, LAMP)["serviceCharacteristics"] = 5
    for name, args in (("hb_set", change(LAMP, "On", True)), ("hb_set_many", many((LAMP, "On", True)))):
        assert set(blocked(ctx, name, args)) == {"error"}


@pytest.mark.parametrize("args", [
    {}, {"accessory": LAMP}, {"accessory": 5, "characteristic": "On", "value": True},
    {"changes": "x"}, {"changes": [5]}, {"changes": [{"accessory": LAMP}]},
])
def test_arguments_that_do_not_fit_are_left_alone_and_never_asked_about(hb, args):
    _, ctx = hb
    for name in ("hb_set", "hb_set_many"):
        assert ctx.fire(tool_events.edit_args, name, args) is None
        # Hermes refuses these itself before it gets this far
        assert ctx.fire(tool_events.before_call, name, args)["action"] == "block"


def test_the_lookup_sees_the_profile_of_the_call(hb, monkeypatch):
    """Hermes keeps the active profile in a context variable, which a new thread does not have."""
    _, ctx = hb
    profile = contextvars.ContextVar("profile", default=None)

    class ProfileSecrets(FakeSecrets):
        def get(self, name):
            return super().get(name) if profile.get() == "home" else None

    monkeypatch.setattr(sys.modules[__name__], "FakeSecrets", ProfileSecrets)
    assert "error" in blocked(ctx, "hb_set", change(LAMP, "On", True))
    profile.set("home")
    assert card(ctx, "hb_set", change(LAMP, "On", True)) == "Set On to on: Living Room Lamp"


@pytest.mark.parametrize("name", ["read_file", "terminal", *sorted(READING_TOOLS)])
def test_other_tools_are_left_alone(hb, name):
    fake, ctx = hb
    assert ask(ctx, name, change(LAMP, "On", True)) == (change(LAMP, "On", True), None)
    assert fake.requests == []


def test_every_tool_only_reads_or_asks_first(hb):
    """A new tool fails here until someone decides. One that writes needs the approval."""
    _, ctx = hb
    writes = {"hb_set": change(LAMP, "On", True), "hb_set_many": many((LAMP, "On", True))}
    assert set(ctx.tools) == READING_TOOLS | set(writes)
    for name, args in writes.items():
        assert card(ctx, name, args) == "Set On to on: Living Room Lamp"


def test_the_lookups_and_a_full_batch_fit_in_hermes_time_limit():
    """Hermes ends a tool call after 420 seconds. Its clock runs during the two lookups before the
    call, and stops while the user is asked (agent/tool_executor.py)."""
    batch = sys.modules["hermes_homebridge.homebridge.batch"]
    slowest_request = 100  # the highest timeout_seconds
    assert 2 * approval.LOOKUP_SECONDS + batch.TIME_BUDGET_SECONDS + slowest_request <= 400
