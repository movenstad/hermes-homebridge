"""A stand-in for the Homebridge UI API, built from homebridge-config-ui-x 5.29 source.

It mirrors the parts the plugin uses: login, Bearer auth with expiry, the accessory list,
the per-user room layout, a single accessory, and PUT with the same type checks as
AccessoriesService. ``upgrade()`` switches it to the accessory ids of UI 5.31 and the ``status``
it sends per characteristic. The rest stays as in 5.29.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

USERNAME = "hermes"
PASSWORD = "test-password"
OTP_USERNAME = "with-2fa"  # a user with two-factor authentication on

# Self-signed test certificate for "localhost" only, like the UI's own (ssl.selfSigned)
TLS_DIR = Path(__file__).parent / "tls"
TLS_CERT = TLS_DIR / "cert.pem"

NO_RESPONSE = -70402  # HAPStatus.SERVICE_COMMUNICATION_FAILURE in HAP-NodeJS src/lib/HAPServer.ts
WRITE_ONLY = -70405  # HAPStatus.WRITE_ONLY_CHARACTERISTIC

HANG_UP = object()  # an entry in ``answers``: close the connection without reading the body


def _bad_request(message):
    return 400, {"message": message, "error": "Bad Request", "statusCode": 400}


# What the UI answers when it cannot write to a bridge. hap-client words it (setCharacteristic() in
# src/index.ts of 5.3.0, requestFailure() in 5.6.0), and setAccessoryCharacteristic() in the UI's
# accessories.service.ts turns it into a BadRequestException.
BRIDGE_TIMED_OUT = _bad_request("Failed to control accessory: The operation was aborted due to timeout")
REFUSED_PIN = _bad_request(
    "Failed to control accessory. Make sure the Homebridge pin for 127.0.0.1:51826 is set to 123-45-678."
)
# loadAccessories() in the UI's accessories.service.ts, 5.29.0 to 5.31.0: the accessory list, reads and
# writes of one accessory all go through it.
INSECURE_MODE_OFF = _bad_request("Homebridge must be running in insecure mode to access accessories.")


def _js_string(v) -> str:
    """JavaScript's String(v) for what JSON.parse can give."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e21:
        return str(int(v))
    if isinstance(v, (int, float)):
        # shortcut: Python writes 1e-05 where JS writes 0.00001, only matters below 1e-4
        return repr(v)
    if isinstance(v, list):
        return ",".join("" if x is None else _js_string(x) for x in v)
    if isinstance(v, dict):
        return "[object Object]"
    return v


def parse_int(v) -> float:
    """Number.parseInt(v, 10): the leading integer of String(v), NaN when there is none."""
    m = re.match(r"\s*([+-]?[0-9]+)", _js_string(v))
    return int(m.group(1)) if m else float("nan")


def parse_float(v) -> float:
    """Number.parseFloat(v): the leading decimal number of String(v), NaN when there is none."""
    m = re.match(r"\s*([+-]?(Infinity|([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?))", _js_string(v))
    return float(m.group(1).replace("Infinity", "inf")) if m else float("nan")


def _uid(aid: int, iid: int, typ: str, sep: str = "") -> str:
    """hap-client's uniqueId: no separator up to 5.4.0 (UI 5.29 has 5.3.0), "|" in 5.6.0 (UI 5.31)."""
    return hashlib.sha256(sep.join(["0E:11:22:33:44:55", str(aid), str(iid), typ]).encode()).hexdigest()


def _char(aid, iid, typ, value, fmt, perms, **extra):
    if fmt == "bool" and isinstance(value, bool):
        value = int(value)  # HAP sends bool characteristics as 1/0
    c = {
        "aid": aid, "iid": iid, "uuid": "x", "type": typ, "serviceType": "", "serviceName": "",
        "description": typ, "value": value, "format": fmt, "perms": perms,
        "canRead": "pr" in perms, "canWrite": "pw" in perms, "ev": "ev" in perms,
    }
    c.update(extra)
    return c


def _service(aid, iid, typ, human, name, chars):
    instance = {"name": "Homebridge 1A2B", "displayName": "Homebridge 1A2B", "ipAddress": "127.0.0.1",
                "port": 51826, "username": "0E:11:22:33:44:55", "connectionFailedCount": 0,
                "configurationNumber": "3"}
    for c in chars:
        c["serviceType"] = typ
        c["serviceName"] = name
    return {
        "aid": aid, "iid": iid, "uuid": "x", "type": typ, "humanType": human, "serviceName": name,
        "serviceCharacteristics": chars,
        "accessoryInformation": {"Manufacturer": "Test", "Model": human, "Name": name,
                                 "Serial Number": f"SN-{aid}"},
        "values": {c["type"]: c.get("value") for c in chars},
        "instance": instance,
        "uniqueId": _uid(aid, iid, typ),
        # hap-client: sha256 of instance name, bridge username, manufacturer, name, uuid[:8]
        "nameBasedUniqueId": hashlib.sha256(
            f"{instance['name']}|{instance['username']}|Test|{name}|x".encode()
        ).hexdigest(),
    }


def outlet(aid, iid, serial, name="Outlet 1"):
    """One outlet of a smart plug. Without ``name``, every plug has the same one."""
    s = _service(aid, iid, "Outlet", "Outlet", name, [
        _char(aid, iid + 1, "On", False, "bool", ["pr", "pw", "ev"]),
    ])
    s["accessoryInformation"]["Serial Number"] = serial
    return s


def layout_entry(service, **extra):
    """One service as the UI's saveLayout() writes it to uiAccessoriesLayout.json."""
    entry = {
        "uniqueId": service["uniqueId"],
        "nameBasedUniqueId": service["nameBasedUniqueId"],
        "name": service["serviceName"],
        "serial": service["accessoryInformation"]["Serial Number"],
        "bridge": service["instance"]["username"],
        "aid": service["aid"], "iid": service["iid"], "uuid": service["uuid"],
    }
    entry.update(extra)
    return entry


def initial_services():
    rw = ["pr", "pw", "ev"]
    ro = ["pr", "ev"]
    return [
        # the bridge's own service, hidden by the UI
        _service(1, 8, "ProtocolInformation", "Protocol Information", "Homebridge 1A2B", [
            _char(1, 9, "Version", "1.1.0", "string", ["pr"]),
        ]),
        # homebridge-hue style: a relative dimmer and the Hue API path
        _service(2, 10, "Lightbulb", "Lightbulb", "Living Room Lamp", [
            _char(2, 11, "On", False, "bool", rw),
            _char(2, 12, "Brightness", 40, "int", rw, unit="percentage", minValue=0, maxValue=100, minStep=1),
            _char(2, 13, "BrightnessChange", 0, "int", rw, minValue=-20, maxValue=20),
            _char(2, 14, "Resource", "/lights/1", "string", ["pr"]),
            _char(2, 15, "StatusFault", 0, "uint8", ro, minValue=0, maxValue=1, validValues=[0, 1]),
        ]),
        # adaptive lighting plumbing, as on Hue and Wiz bulbs
        _service(3, 10, "Lightbulb", "Lightbulb", "Kitchen Lamp", [
            _char(3, 11, "On", True, "bool", rw),
            _char(3, 12, "SupportedCharacteristicValueTransitionConfiguration", "AQMBAQE=", "tlv8", ["pr"]),
            _char(3, 13, "CharacteristicValueTransitionControl", "", "tlv8", ["pr", "pw"]),
            _char(3, 14, "CharacteristicValueActiveTransitionCount", 0, "uint8", ["pr", "ev"]),
        ]),
        _service(4, 10, "TemperatureSensor", "Temperature Sensor", "Office Temperature", [
            _char(4, 11, "CurrentTemperature", 21.5, "float", ro, unit="celsius", minValue=-270, maxValue=100),
            # optional on sensors (ServiceDefinitions.ts); bool, NOTIFY and PAIRED_READ only
            # (HAP-NodeJS CharacteristicDefinitions.ts)
            _char(4, 12, "StatusActive", True, "bool", ro),
        ]),
        _service(5, 10, "LockMechanism", "Lock Mechanism", "Front Door", [
            _char(5, 11, "LockCurrentState", 1, "uint8", ro, minValue=0, maxValue=3),
            _char(5, 12, "LockTargetState", 1, "uint8", rw, minValue=0, maxValue=1, minStep=1, validValues=[0, 1]),
        ]),
        # renamed in Apple Home, which writes the new name back to ConfiguredName
        _service(6, 10, "Thermostat", "Thermostat", "Hallway Thermostat", [
            _char(6, 9, "ConfiguredName", "Upstairs Heat", "string", rw),
            _char(6, 11, "CurrentTemperature", 20.0, "float", ro, unit="celsius"),
            _char(6, 12, "TargetTemperature", 20.0, "float", rw, unit="celsius", minValue=10, maxValue=38, minStep=0.5),
        ]),
    ]


def tv_services():
    """A TV the way HAP-NodeJS builds one: Television, TelevisionSpeaker and one InputSource per
    input, all on one accessory (aid). Write-only characteristics have no value."""
    rw = ["pr", "pw", "ev"]
    ro = ["pr", "ev"]
    wo = ["pw"]
    tv = [
        _service(7, 10, "Television", "Television", "Den TV", [
            _char(7, 11, "Active", 1, "uint8", rw, minValue=0, maxValue=1),
            _char(7, 12, "ActiveIdentifier", 1, "uint32", rw),
            _char(7, 13, "ConfiguredName", "Den TV", "string", rw),
            _char(7, 14, "RemoteKey", None, "uint8", wo, minValue=0, maxValue=16, minStep=1,
                  validValues=list(range(17))),
            _char(7, 15, "SleepDiscoveryMode", 1, "uint8", ro, minValue=0, maxValue=1),
        ]),
        _service(7, 20, "TelevisionSpeaker", "Television Speaker", "Den TV Speaker", [
            _char(7, 21, "Mute", False, "bool", rw),
            _char(7, 22, "VolumeSelector", None, "uint8", wo, minValue=0, maxValue=1, minStep=1, validValues=[0, 1]),
        ]),
    ]
    for i, (configured, visibility) in enumerate((("Game Console", 0), ("Streaming Box", 0), ("Antenna", 1)), 1):
        tv.append(_service(7, 30 + 10 * i, "InputSource", "Input Source", f"HDMI {i}", [
            _char(7, 31 + 10 * i, "Identifier", i, "uint32", ["pr"]),
            _char(7, 32 + 10 * i, "ConfiguredName", configured, "string", rw),
            _char(7, 33 + 10 * i, "InputSourceType", 3, "uint8", ro),
            _char(7, 34 + 10 * i, "IsConfigured", 1, "uint8", rw),
            _char(7, 35 + 10 * i, "CurrentVisibilityState", visibility, "uint8", ro),
        ]))
    return tv


def position_services():
    """The three services with a TargetPosition (HAP-NodeJS ServiceDefinitions.ts), all closed."""
    rw = ["pr", "pw", "ev"]
    ro = ["pr", "ev"]
    percent = {"unit": "percentage", "minValue": 0, "maxValue": 100, "minStep": 1}
    return [
        _service(aid, 10, typ, human, name, [
            _char(aid, 11, "CurrentPosition", 0, "uint8", ro, **percent),
            _char(aid, 12, "PositionState", 2, "uint8", ro, minValue=0, maxValue=2, validValues=[0, 1, 2]),
            _char(aid, 13, "TargetPosition", 0, "uint8", rw, **percent),
        ])
        for aid, typ, human, name in (
            (8, "Door", "Door", "Garden Door"),
            (9, "Window", "Window", "Roof Window"),
            (10, "WindowCovering", "Window Covering", "Study Blind"),
        )
    ]


class FakeHomebridge:
    def __init__(self, tls: bool = False, auth: str = "form", tv: bool = False, positions: bool = False):
        self.tls = tls
        self.auth = auth  # ui.auth: "form" or "none"
        self.services = (
            initial_services() + (tv_services() if tv else []) + (position_services() if positions else [])
        )
        # uiAccessoriesLayout.json: one room layout per UI username
        self.layouts: dict[str, list] = {}
        self.layout_broken = False  # answer 404, like a UI without the layout route
        self.insecure = True  # Homebridge's insecure mode, "Enable UI Accessory Control" in the UI
        self.tokens: dict[str, str] = {}
        self.logins = 0
        self.requests: list[tuple[str, str]] = []
        # Called with the service after each accepted PUT, before the answer is built: a
        # stand-in for what the device plugin does meanwhile (for example set StatusFault).
        # When it returns an answer (see ``answers``), that is sent instead of the updated service.
        self.after_put = None
        # (accessory, characteristic) pairs: ones the device does not answer reads for, and ones
        # whose writes the device plugin rejects.
        self.not_responding: set[tuple[str, str]] = set()
        self.refused: set[tuple[str, str]] = set()
        self.sends_status = False  # upgrade() turns it on
        # Canned answers by (method, path): (status, payload, headers). A bytes payload is sent
        # as it is. Stands in for what a proxy or a broken server might answer instead. Bytes in
        # place of the tuple go on the wire without a status line or headers, so b"" drops the
        # connection. A callable is called for the answer, which it may delay.
        self.answers: dict[tuple[str, str], Any] = {}
        self._n = 0
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        if tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(TLS_CERT, TLS_DIR / "key.pem")
            self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return self.server.server_address[1]

    @property
    def url(self) -> str:
        return f"{'https' if self.tls else 'http'}://127.0.0.1:{self.port}"

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def expire_tokens(self):
        self.tokens.clear()

    def set_value(self, name, characteristic, value):
        """Change a value behind the plugin's back, as a device plugin would."""
        s = next(s for s in self.services if s["serviceName"] == name)
        next(c for c in s["serviceCharacteristics"] if c["type"] == characteristic)["value"] = value
        s["values"][characteristic] = value

    def upgrade(self):
        """What upgrading the UI from 5.29 to 5.31 does: every accessory gets a new id and keeps
        the old one as legacyUniqueId (hap-client 5.6.0). Saved layouts stay as they are: the UI
        only writes one when a user changes the Accessories page (saveLayout()). Reads of one
        accessory and write answers get a status per characteristic."""
        self.sends_status = True
        for s in self.services:
            s["legacyUniqueId"] = s["uniqueId"]
            s["uniqueId"] = _uid(s["aid"], s["iid"], s["type"], sep="|")

    def find(self, uid):
        """UI 5.31's findService(). UI 5.29 looks at uniqueId only, and sends no legacyUniqueId."""
        found = next((s for s in self.services if s["uniqueId"] == uid), None)
        legacy = [s for s in self.services if s.get("legacyUniqueId") == uid]
        return found or (legacy[0] if len(legacy) == 1 else None)

    def refreshed(self, s, listed=None):
        """The service as hap-client's refreshServiceCharacteristics() leaves it (src/index.ts):
        5.4.0 and later (UI 5.30.0) put a status on each characteristic that can be read, zero when
        it answered. 5.3.0 (UI 5.29) drops the status. One that does not respond keeps the value it
        had in ``listed``, the service before a write. The accessory list never goes through this."""
        listed, s = listed or s, copy.deepcopy(s)
        for c, had in zip(s["serviceCharacteristics"], listed["serviceCharacteristics"]):
            answers = (s["serviceName"], c["type"]) not in self.not_responding
            if not answers:
                c["value"] = s["values"][c["type"]] = had["value"]
            if self.sends_status and c["canRead"]:
                c["status"] = 0 if answers else NO_RESPONSE
        return s

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, payload, headers=None):
                body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _reply(self, answer):
                if callable(answer):
                    answer = answer()
                if isinstance(answer, bytes):
                    self.wfile.write(answer)
                else:
                    self._send(*answer)

            def _canned(self, method):
                fake.requests.append((method, self.path))
                answer = fake.answers.get((method, self.path))
                if answer is not None and answer is not HANG_UP:
                    self.rfile.read(int(self.headers.get("Content-Length") or 0))
                    self._reply(answer)
                return answer is not None

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n) or b"{}")

            def _authed(self):
                auth = self.headers.get("Authorization") or ""
                if not auth.startswith("Bearer ") or auth[7:] not in fake.tokens:
                    self._send(401, {"message": "Unauthorized", "statusCode": 401})
                    return False
                return True

            def _token(self, user):
                fake._n += 1
                fake.logins += 1
                tok = f"tok{fake._n}"
                fake.tokens[tok] = user
                return self._send(201, {"access_token": tok, "token_type": "Bearer", "expires_in": 28800})

            def do_POST(self):
                if self._canned("POST"):
                    return
                if self.path == "/api/auth/login":
                    body = self._body()
                    if body.get("username") == OTP_USERNAME and body.get("password") == PASSWORD:
                        # AuthService.authenticate: otpActive and no otp
                        return self._send(412, {"message": "2FA Code Required", "statusCode": 412})
                    if body.get("username") == USERNAME and body.get("password") == PASSWORD:
                        return self._token(USERNAME)
                    return self._send(403, {"message": "Username or password is incorrect.", "statusCode": 403})
                if self.path == "/api/auth/noauth":
                    # AuthService.generateNoAuthToken: only with auth "none", as the first admin
                    self._body()
                    if fake.auth != "none":
                        return self._send(401, {"message": "Unauthorized", "statusCode": 401})
                    return self._token("admin")
                self._send(404, {"message": "Not Found"})

            def do_GET(self):
                if self._canned("GET") or not self._authed():
                    return
                if self.path != "/api/accessories/layout" and not fake.insecure:
                    return self._send(*INSECURE_MODE_OFF)
                if self.path == "/api/accessories":
                    return self._send(200, fake.services)
                if self.path == "/api/accessories/layout" and not fake.layout_broken:
                    # AccessoriesService.getAccessoryLayout(req.user.username)
                    user = fake.tokens[self.headers["Authorization"][7:]]
                    if user in fake.layouts:
                        return self._send(200, fake.layouts[user])
                    return self._send(200, [{"name": "Default Room", "isDefault": True, "services": []}])
                if self.path.startswith("/api/accessories/"):
                    s = fake.find(self.path.rsplit("/", 1)[1])
                    if not s:
                        return self._send(400, {"message": "Service with uniqueId not found.", "statusCode": 400})
                    return self._send(200, fake.refreshed(s))
                self._send(404, {"message": "Not Found"})

            def do_PUT(self):
                if self._canned("PUT") or not self._authed():
                    return
                if not fake.insecure:
                    return self._send(*INSECURE_MODE_OFF)
                s = fake.find(self.path.rsplit("/", 1)[1])
                if not s:
                    return self._send(400, {"message": "Service not found.", "statusCode": 400})
                body = self._body()
                c = next((c for c in s["serviceCharacteristics"] if c["type"] == body.get("characteristicType")), None)
                if not c or not c["canWrite"]:
                    types = ", ".join(f"'{x['type']}'" for x in s["serviceCharacteristics"] if x["canWrite"])
                    return self._send(400, {"message": f"Invalid characteristicType. Valid types are: {types}."})
                v = body.get("value")
                if v is None or v == "":  # AccessorySetCharacteristicDto: @IsDefined, @IsNotEmpty
                    return self._send(400, {"message": ["value should not be empty"], "error": "Bad Request", "statusCode": 400})
                # setAccessoryCharacteristic: uint formats and float only. "int" (Brightness) goes
                # through as sent, and parseInt/parseFloat read a leading number ("0abc" is 0).
                parse = parse_int if c["format"].startswith("uint") else parse_float if c["format"] == "float" else None
                if parse:
                    v = parse(v)
                    if v != v:
                        return self._send(400, {"message": "Invalid value. The value must be a number."})
                    if ("minValue" in c and v < c["minValue"]) or ("maxValue" in c and v > c["maxValue"]):
                        return self._send(400, {"message": f"Invalid value. The value must be between {c.get('minValue')} and {c.get('maxValue')}."})
                elif c["format"] == "bool":
                    if isinstance(v, str):
                        v = {"true": True, "1": True, "false": False, "0": False}.get(v.lower(), v)
                    elif isinstance(v, (int, float)) and not isinstance(v, bool):
                        v = v == 1
                    if not isinstance(v, bool):
                        return self._send(400, {"message": "Invalid value. The value must be a boolean (true or false)."})
                if (s["serviceName"], c["type"]) in fake.refused:
                    # The bridge answers 207. hap-client 5.5.0 and later (UI 5.30.2) throw on it before
                    # any read-back (assertWritten()), and the UI returns the service as the list had
                    # it, without a status. 5.3.0 does not look at the 207.
                    return self._send(200, s)
                if c["format"] == "bool":
                    v = int(v)  # stored and read back from HAP as 1/0
                listed = copy.deepcopy(s)
                c["value"] = v
                s["values"][c["type"]] = v
                answer = fake.after_put(s) if fake.after_put else None
                self._reply((200, fake.refreshed(s, listed)) if answer is None else answer)

        return Handler
