# Plan

Where hermes-homebridge stands and what comes next. Update this file in the same PR as the
work it describes.

Goal: a plugin that works for any Homebridge setup, not just the one it was built on. Every
statement about Homebridge behaviour is checked against source (homebridge-config-ui-x 5.29 and
5.31, @homebridge/hap-client 5.3 to 5.6, HAP-NodeJS), not guessed.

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
| 0.7.0 | `hb_set_many`: up to 20 named changes in one call, in order. All names resolved before any write; one result per change (`done`, `failed`, `blocked`, `skipped_fault`, `not_started`); faulted accessories skipped; no new write after 300 s. Accessories are named one by one, never picked by room. Only covered by the fake server so far |
| 0.7.1 | The "use an http:// URL" hint also shows with newer OpenSSL (`record layer failure`). CI runs pytest on Python 3.11 to 3.14 and the plugin checks |
| 0.8.0 | Accessory filter: `accessory_denylist`, `accessory_allowlist` and `read_only_accessories`, with name, id, `room:` and `type:` glob patterns. Hidden accessories are left out everywhere and refused by name or id; read-only ones are listed with `read_only: true` and every write is refused before the guard. Room patterns fail closed when the layout cannot be read. Only covered by the fake server so far |
| 0.9.0 | TV inputs folded out of `hb_list_accessories` and `/homebridge` while their Television is listed, as in the UI. Still found by id and name; the Television detail lists them. Only covered by the fake server so far |
| 0.10.0 | `fault: true` also from a sensor's `StatusActive` false, left out of listed values like `StatusFault`; `fault_note` names the signal; `hb_set_many` skips such sensors. Only covered by the fake server so far |
| 0.10.1 | Connection hardening (#27): secrets only through Hermes' profile secret scope, no `os.environ` fallback; redirects and URLs with a login in them refused; answers capped at 8 MiB; answers of the wrong JSON shape are errors; a write is never resent after a 401; a malformed write answer is `unconfirmed`. README spells out what plain HTTP exposes. Only covered by the fake server so far |
| 0.10.2 | Fail closed on settings (#28): a true/false setting that is not true or false, a filter list with an empty entry, a wrong type or an empty `room:`/`type:`, or a setting Hermes cannot read stops the call instead of falling back to a default. Room and name patterns now both require the UI layout. README says what hidden accessories still reveal. Only covered by the fake server so far |
| 0.10.3 | Write checks (#29): every value is checked against the characteristic's format, min, max, step and valid values before the guard and before any PUT, so `0abc` or `0.9` can no longer slip past the unlock guard; the guard fails closed on values it cannot read. A write answer without the written characteristic is `unconfirmed`. `hb_set_many` times its budget on the token's suspend-aware clock. The fake parses values like UI 5.29 (`parseInt`/`parseFloat`, `int` format passed through). Only covered by the fake server so far |
| 0.10.4 | Accessories recognised as in UI 5.31 (#36): ids from before UI 5.30.2 (`legacyUniqueId`) keep working in the filter lists and tools; rooms and UI names tell same-named accessories apart by serial number, and each layout entry is used once. Checked live on UI 5.31.0: old ids in the tools and in the read-only list, with single and batch writes. Old ids in the deny and allow lists, old ids that several accessories shared, and same-named accessories are only covered by the fake server so far |
| 0.10.5 | Writes without a clear answer (#39): a timeout, a dropped connection, a broken answer, an HTTP 5xx or a bridge that does not answer the UI makes a write `unconfirmed`, not failed. An unexpected error stays with its change, so a batch always returns one result per change. Broken answers to reads are errors in plain words. Checked live on UI 5.31.0: normal single and batch writes still come back as done. The failures themselves are only covered by the fake server so far |
| 0.10.6 | The exact name of a hidden accessory is refused (#37). Before, it could fall through to a visible accessory with a longer name and switch that one. Spaces around a Homebridge name no longer get it past the filter's name patterns. Checked live on UI 5.31.0, with accessories hidden by id: a service name and a UI name that 0.10.5 matched to another accessory are refused for reads, single writes and batches, and a visible accessory whose exact name is part of another's is still read and written. Names with spaces around them, configured names and the allow list are only covered by the fake server so far |
| 0.10.7 | Two kinds of filter entries that protect nothing stop the call (#38): a `room:` entry in the deny or read-only list that fits no room, which changes what 0.8.0 did, and in all three lists an unknown prefix such as `rooms:` that is no accessory name either. The error names the entry, the setting and the fix. Brackets in patterns are ordinary characters. Checked live on UI 5.31.0: a misspelled room in the read-only list, which 0.10.6 accepted without a word, stops every tool and `/homebridge`; the right room makes only that room read-only; `rooms:` in the deny list stops every tool. A UI user without rooms, an unknown room in the deny list, an empty accessory list, and names with a colon or brackets are only covered by the fake server so far |
| 0.11.0 | No Response and values that did not take (#40): `hb_set` flags `differs: true` like `hb_set_many`; `hb_get_accessory` and both write tools name the characteristics that did not answer in `not_responding` (UI 5.30.0 and later); a write whose own characteristic did not answer, or that the device plugin refused on UI 5.30.2 and later, is `unconfirmed`; a `StatusActive` that did not answer is no longer a fault, except in listings, which cannot tell. Checked live on UI 5.31.0 with a Wiz bulb: without power, 0.10.7 read it without a warning and called a write a success, while 0.11.0 names every characteristic in `not_responding` and both write tools say `unconfirmed`; with power back, the read is clean and a level the bulb rounds comes back with `differs: true` from `hb_set`. A write that works but does not respond to the read-back, a silent `StatusActive`, and other UI versions are only covered by the fake server so far |
| 0.12.0 | Motorised doors and windows guarded (#41). **Changes default behaviour:** opening a Door or Window accessory, also partly, is refused until `allow_unsecure_actions` is on. Closing fully is still allowed, and blinds (Window Covering) work as before. README lists what the guard does not cover. Only covered by the fake server so far |
| 0.12.1 | Setup errors (#42): a `timeout_seconds` that is not a number stops the call, and values are kept between 3 and 100. Login messages point at the `.env` of the profile in use. An empty accessory list gives the same message in every tool and `/homebridge`: Homebridge may be stopped or restarting. The insecure mode error says where to turn it on. A refused Homebridge pin names the bridge without the pin, and anything shaped like a pin in the UI's error texts is masked. The time limit of `hb_set_many` counts the reads before the first write. Checked live on UI 5.31.0: 0.12.0 ignored a timeout that is not a number, while 0.12.1 stopped every tool and `/homebridge` until it was fixed, and normal reads and writes work. While Homebridge restarted, all four tools gave the empty list message. Checked against a throwaway Homebridge 2.6.0 with UI 5.31.0 and virtual lamps: the insecure mode error, the login messages, the 3 to 100 limits, the batch time limit, and a refused pin, which 0.12.0 showed and 0.12.1 does not. After more than five failed reads in a row the UI kept answering with an empty list until its Accessories page was opened, so the message says to open it. Other UI versions are only covered by the fake server so far |
| 0.13.0 | Built on the Hermes plugin SDK (`hermes_sdk`), which the Hermes catalog checks for (#31). **Needs Hermes 1.1.0.** The tools, the command, the skill, the settings and the unlock guard are the same. Hermes now refuses arguments that do not fit a tool's signature before the plugin runs: an unknown argument, a missing one, a list or null as `value`, or a single change sent to `hb_set_many` without a list around it, which 0.12.1 accepted. `plugin.yaml` declares `HOMEBRIDGE_URL`, since Hermes hands out only declared names. Checked in Hermes 1.1.0 with `plugins.isolation` set to `in_process` and to `host`, against the fake server. Checked live with `in_process`: `/homebridge`, listing a room, a lamp off and on, and an unknown argument refused. The unlock guard and the filter lists are only covered by the fake server for this version |
| 0.13.1 | Skill: scheduled jobs. A job that names no toolsets and only messages the user runs without the Homebridge tools, so the skill now tells the agent to name them, to settle accessories and values before the job is saved, and to say how often a job checks. Checked with real scheduled runs on Hermes 1.1.0 against the fake server |
| 0.13.2 | The commands for the three filter lists, in the error messages and the README, now store a list. Before, they stored text, which worked but made Hermes warn about its type, and two refusals gave a command without a value. They also say that the command replaces the whole list. Text with commas still works |
| 0.14.0 | Approval before every write (#58). **Changes default behaviour:** Hermes shows the user the accessories and values before `hb_set` or `hb_set_many` changes anything, one card per call, and nothing is sent after a no or no answer. Hermes settings such as `/yolo` skip the card. **Scheduled jobs that switch something stop** until the user has answered always to that exact change. The call is tied to accessory ids before the card, so a rename while it is open cannot move the write. A change that would be refused anyway gets no card, or a mark on the card of a batch, and a marked one stays refused for that call. A text over 300 characters is refused. A batch starts no new write after 260 s, since the lookups for the card count toward Hermes' limit. Checked against the fake server with the real tool dispatch and approval gate of Hermes 1.1.0, with `plugins.isolation` set to `in_process` and to `host`: approve, deny, session, always, no answer, nobody present, and a call marked as a scheduled job before and after always. Checked live on Homebridge 2.6.0 with UI 5.31.0, in the Hermes desktop app: no, once, session, always, and one card for three lights. Real scheduled jobs were blocked before an always answer, ran that exact change after it, and were blocked for another value and for a change that only had a session answer. Looking up, checking and writing took about half a second, apart from the wait for the answer. Not checked: a chat app such as Discord |

## Next

### 1. Scenes

Named sets of settings run with one call, for example "movie": cinema lights off, TV on.

- Store them in plugin config (`settings.scenes`), a list of `{accessory, characteristic,
  value}` per scene name, so they survive updates and need no files. That is the shape of
  `hb_set_many`'s `changes`, so a scene is a saved batch.
- New tool `hb_scene` (list, run) and `/homebridge scene <name>`. Running calls
  `write_batch()` in `homebridge/batch.py`, so name checks, the guard, fault skips and the
  time limit come with it.
- Running a scene needs the approval too: add the tool to `WRITING_TOOLS` in
  `homebridge/approval.py`, with the scene's changes on the card. `/homebridge scene` is typed by
  the user and does not go through Hermes' tool approval, so decide what it should do.
- Open question: let the agent create scenes, or only the user through `hermes config set`?
  Leaning towards user-only, since scenes can include unlocking.

### 2. Push events

Let a state change (motion, door opened, leak) wake the agent instead of polling.

- The UI pushes accessory changes over socket.io (`src/modules/accessories/accessories.gateway.ts`;
  confirm the namespace and event names there). The plugin is
  standard library only, so this needs a small socket.io/Engine.IO client (polling transport is
  plain HTTP) or a new dependency. Decide which before starting.
- Check first what Hermes offers a plugin for starting a turn or posting a message from a
  background thread, and how it behaves when the gateway restarts.
- Filter to a configured list of accessories and characteristics, with rate limiting. Never
  forward every change. Never forward a change to an accessory the accessory filter hides.

## Smaller items

- Going public (#30): the repository keeps its history. A review found no credentials, and the
  owner accepted what is left in the early history. A rewrite would not remove it from GitHub,
  which keeps pull-request refs and edit history. The owner changes the visibility.
- Hermes catalog (#31): the license and the metadata are in place. The owner submits the catalog
  entry once the repository is public.

## Out of scope

Rejected requests with their reasons are in `.out-of-scope/`.

- The UI layout's `hidden` flag. It is one UI user's display preference. Use the accessory
  filter instead (`.out-of-scope/ui-layout-hidden-flag.md`, #16).
- Matter accessories. `GET /api/accessories` lists HAP services only, and the UI controls
  Matter over its socket.
- HomeKit "No Response" in listings, and anywhere on UI 5.29. The UI's accessory list has no
  `status` (checked up to 5.31.0), so showing it would take one request per accessory. The
  hap-client of UI 5.29 drops the status codes altogether. There only `StatusFault` and a sensor's
  `StatusActive`, where a plugin sets them, are visible.
- Apple Home names and rooms that never reach Homebridge.
