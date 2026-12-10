# hermes-homebridge

A Hermes plugin that controls Homebridge accessories. It talks to the Homebridge UI
(homebridge-config-ui-x) REST API, so anything Homebridge exposes to Apple Home can be read
and switched from Hermes chat.

Standard library only. No extra Python packages.

## What you get

| Piece | Name | Does |
|---|---|---|
| Tool | `hb_list_accessories` | Lists accessories with room, current values and what can be set. Optional name or room filter. |
| Tool | `hb_get_accessory` | Reads one accessory live, with min, max, step and valid values. |
| Tool | `hb_set` | Sets one characteristic (`On`, `Brightness`, `TargetTemperature`, ...). Takes a name or an id. |
| Command | `/homebridge [filter]` | Quick status list in chat, grouped by room, without a model call. |
| Skill | `hermes-homebridge:homebridge` | Characteristic names and values, so the agent does not guess. |

The tools are in the `homebridge` toolset and only show up once credentials are set.

## Rooms

Rooms come from the Accessories page of the Homebridge UI. The UI keeps a separate room
layout for every UI user, so arrange the rooms while logged in as the user Hermes uses.
Apple Home rooms are not visible to Homebridge and cannot be used.

With rooms set up, every accessory gets a `room`, `hb_list_accessories` takes `room="Office"`,
and room names work in name filters (`office lights`, or `hb_set` on `office lamp`).
Accessories you have not placed show up in the default room, as in the UI. Without rooms the
plugin works as before.

## Safety

Unlocking a lock, opening a garage door and disarming a security system are refused by
default. Locking, closing and arming always work. To allow the rest:

```bash
hermes config set plugins.entries.hermes-homebridge.settings.allow_unsecure_actions true
```

## Requirements

- Homebridge with the Homebridge UI (tested against Homebridge 2.4.0, UI 5.29.0).
- Homebridge in insecure mode, which accessory control in the UI needs anyway. It is the
  default for `hb-service` installs. Check under Homebridge UI > Settings.
- A Homebridge UI user for Hermes. A non-admin user without 2FA is enough, since the
  accessory API needs no admin rights. Create it under Homebridge UI > User Accounts.

## Install

```bash
hermes plugins install movenstad/hermes-homebridge --enable
```

The installer asks for `HOMEBRIDGE_USERNAME` and `HOMEBRIDGE_PASSWORD` and stores them in
`~/.hermes/.env`. Then point it at your Homebridge UI. Use the IP if `homebridge.local` does
not resolve on the Hermes host:

```bash
hermes config set plugins.entries.hermes-homebridge.settings.url http://192.168.1.50:8581
```

Restart the gateway (`systemctl --user restart hermes-gateway`) and try `/homebridge`. The
same goes for updates: the gateway keeps the old plugin code loaded until it restarts, and a
new session is not enough.

The tools leave out HAP plumbing: services the Homebridge UI hides too (Protocol Information,
camera stream management and the like), binary `tlv8` characteristics such as the adaptive
lighting transition setup, and homebridge-hue's `Resource` and `BrightnessChange`.
`hb_get_accessory` still shows the last two.

## Settings

| Key under `plugins.entries.hermes-homebridge.settings` | Default | Meaning |
|---|---|---|
| `url` | empty | Homebridge UI address. Empty falls back to `HOMEBRIDGE_URL`, then `http://homebridge.local:8581`. |
| `allow_unsecure_actions` | `false` | Allow unlock, open and disarm. |
| `timeout_seconds` | `25` | Per-request timeout. Listing can be slow with many child bridges. |

## Limits

- HAP accessories only. Matter-only accessories are not in the REST API's control path.
- No push events yet. Hermes reads state when asked, or on a cron schedule.
- Read-backs (`now` from `hb_set`, and `hb_get_accessory`) are Homebridge's view of the
  device. A device plugin that polls slowly (Wiz and other Wi-Fi bulbs, cloud plugins) can
  report the new value before the device has actually changed, or miss a change made
  elsewhere.
- The login token lasts as long as the UI session timeout (8 hours by default). The plugin
  logs in again by itself.

## Development

```bash
python -m pytest        # needs pytest; runs against a fake Homebridge API in tests/
hermes plugins validate .
hermes plugins doctor . --ci
```

`tests/fake_homebridge.py` copies the request handling of homebridge-config-ui-x 5.29
(login, Bearer auth, the accessory list, and the PUT type checks).
