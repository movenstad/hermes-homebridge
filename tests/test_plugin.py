"""Behaviour tests against the fake Homebridge API. Run: python -m pytest tests"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).parent))

from fake_homebridge import PASSWORD, USERNAME, FakeHomebridge  # noqa: E402


def _load_plugin():
    spec = importlib.util.spec_from_file_location(
        "hermes_homebridge", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hermes_homebridge"] = mod
    spec.loader.exec_module(mod)
    return mod


plugin = _load_plugin()
tools = sys.modules["hermes_homebridge.tools"]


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
    tools._clients.clear()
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
    assert set(ctx.tools) == {"hb_list_accessories", "hb_get_accessory", "hb_set"}
    assert "homebridge" in ctx.commands and "homebridge" in ctx.skills
    # manifest declares exactly what register() registers
    manifest = (ROOT / "plugin.yaml").read_text()
    for name in ctx.tools:
        assert f"- {name}" in manifest


def test_check_fn_follows_credentials(hb, monkeypatch):
    _, ctx = hb
    check = ctx.tools["hb_set"][1]
    assert check() is True
    monkeypatch.delenv("HOMEBRIDGE_PASSWORD")
    assert check() is False


def test_list_and_filter(hb):
    fake, ctx = hb
    out = call(ctx, "hb_list_accessories")
    assert out["count"] == 5
    lamp = next(a for a in out["accessories"] if a["name"] == "Living Room Lamp")
    assert lamp["values"] == {"On": False, "Brightness": 40}
    assert lamp["writable"] == ["On", "Brightness"]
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
    assert "Use the Pi's IP" in out["error"]


def test_slash_command(hb):
    _, ctx = hb
    text = ctx.commands["homebridge"]("thermostat")
    assert "Hallway Thermostat (Thermostat)" in text and "TargetTemperature 20" in text
    assert "5 accessories" in ctx.commands["homebridge"]("")


def test_url_normalisation():
    from hermes_homebridge.client import normalize_url
    assert normalize_url("http://homebridge.local:8581/login") == "http://homebridge.local:8581"
    assert normalize_url("192.168.1.77:8581/") == "http://192.168.1.77:8581"
