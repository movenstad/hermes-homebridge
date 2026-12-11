# Plan

Where hermes-homebridge stands and what comes next. Update this file in the same PR as the
work it describes.

Goal: a plugin that works for any Homebridge setup, not just the one it was built on. Every
statement about Homebridge behaviour is checked against the source of the versions named in
the README (homebridge-config-ui-x 5.29, @homebridge/hap-client 5.3, HAP-NodeJS), not
guessed.

## Done

| Version | What |
|---|---|
| 0.1.0 | Tools `hb_list_accessories`, `hb_get_accessory`, `hb_set`, the `/homebridge` command, bundled skill, unlock/open/disarm guard |
| 0.1.x | Bools reported as true/false; hint to use an IP when a `.local` name does not resolve |
| 0.2.0 | Rooms from the UI layout (`GET /api/accessories/layout`, per UI user), `room` filter, room words in names |
| 0.2.1 | HAP plumbing hidden (Protocol Information, tlv8 blobs, transition counters, homebridge-hue extras) |
| 0.3.0 | HTTPS with `verify_ssl` / `ca_file` (the UI's self-signed certificate), UIs without authentication (`/api/auth/noauth`), clear 2FA and login errors |
| 0.4.0 | `other_names`: `ConfiguredName` written back by Apple Home and `customName` from the UI layout, usable as names |
| 0.5.0 | `fault: true` from `StatusFault 1`, with a note that values may be stale |
| 0.6.0 | Skill covers climate, blinds, locks, security, water and TV values (checked against HAP-NodeJS); `hb_get_accessory` on a Television lists `inputs` and `speaker`. Only covered by the fake server so far |
| 0.6.1 | Hints and docs name the Homebridge host instead of assuming a Raspberry Pi |
| 0.6.2 | Code split into `Accessory`, `Home`, `write()` and `connect()` (see AGENTS.md). Values for string characteristics stay strings; one accessory list request per call; `/homebridge` never raises |

## Next

### 1. Switch a room or several accessories in one call

"Turn off the office lights" takes one `hb_set` per light today.

Proposal: give `hb_set` optional `room` and `accessories` (list) parameters as alternatives to
`accessory`, plus an optional `type` filter (for example `Lightbulb`, so the office fan is
left alone).

- Build it from what is there: `Home.select` (add the `type` filter there) picks the
  accessories, then one `write()` per accessory. `write()` already returns an outcome instead
  of raising, and holds the guard.
- Apply the characteristic to every match that has it writable. Report one result per
  accessory (`accessory`, `now`, `error`) and a summary; one failure must not stop the rest.
- Run the unlock/open/disarm guard per accessory. A blocked one is reported, the rest go ahead.
- Skip accessories with `fault: true` and say so, rather than reporting them as switched.
- Keep the skill rule: list first and confirm before switching more than a handful.
- Writes go one after another, not in parallel, to stay gentle on small hosts: the UI reloads
  every accessory from the bridges on each PUT (`setAccessoryCharacteristic` in
  `accessories.service.ts`). Watch the total time against `timeout_seconds`.
- Tests: mixed room (lights and a lock), one PUT failing, a faulted accessory, the `type` filter.

### 2. Scenes

Named sets of settings run with one call, for example "movie": cinema lights off, TV on.

- Store them in plugin config (`settings.scenes`), a list of `{accessory, characteristic,
  value}` per scene name, so they survive updates and need no files.
- New tool `hb_scene` (list, run) and `/homebridge scene <name>`. Running reuses the batch code
  from step 1, including the guard.
- Open question: let the agent create scenes, or only the user through `hermes config set`?
  Leaning towards user-only, since scenes can include unlocking.

### 3. Push events

Let a state change (motion, door opened, leak) wake the agent instead of polling.

- The UI pushes accessory changes over socket.io (`src/modules/accessories/accessories.gateway.ts`;
  confirm the namespace and event names there). The plugin is
  standard library only, so this needs a small socket.io/Engine.IO client (polling transport is
  plain HTTP) or a new dependency. Decide which before starting.
- Check first what Hermes offers a plugin for starting a turn or posting a message from a
  background thread, and how it behaves when the gateway restarts.
- Filter to a configured list of accessories and characteristics, with rate limiting. Never
  forward every change.

## Smaller items

- `hb_list_accessories` shows every TV input as its own row. Now that the Television detail
  lists them, consider folding Input Source rows away from the list.
- The UI layout has a per-user `hidden` flag. Decide whether hidden accessories should be left
  out of listings (they still need to be reachable by id).
- `StatusActive: false` means a sensor is not working. Consider folding it into `fault`.
- A CI workflow that runs pytest on pull requests. Needs a maintainer to add it under
  `.github/workflows/`.
- Before the repository goes public: the early history contains values from a real install, so
  publish from a fresh history.

## Out of scope

- Matter accessories. `GET /api/accessories` lists HAP services only, and the UI controls
  Matter over its socket.
- HomeKit "No Response". hap-client drops per-characteristic HAP status codes, so a device that
  stops answering just keeps its last values in the UI API. Only `StatusFault`, where a plugin
  sets it, is visible.
- Apple Home names and rooms that never reach Homebridge.
