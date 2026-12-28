<p align="center"><img src="assets/banner.jpg" alt="Homebridge for Hermes Agent" width="100%"></p>

# Homebridge for Hermes Agent

A community plugin for [Hermes Agent](https://github.com/NousResearch/hermes-agent) that reads and controls your [Homebridge](https://homebridge.io) accessories. It talks to the Homebridge UI (homebridge-config-ui-x) REST API, so the lights, switches, sensors, thermostats, locks, blinds and TVs that Homebridge puts in Apple Home can be read and switched from any Hermes chat.

No extra Python packages: only the standard library and what Hermes ships.

> Not affiliated with or endorsed by the Homebridge project, Apple or Nous Research. The Homebridge name and logo belong to the Homebridge project.

## What you can do

Ask in plain words. The agent finds the accessory and checks what it can set, Hermes asks you before anything changes, and the agent reports what Homebridge says back.

| You say | What the agent does |
|---|---|
| "What is on in the Lounge?" | Lists the room with `hb_list_accessories` |
| "Dim the Living Room Lamp to 30%" | Sets `Brightness` with `hb_set` |
| "Turn off the lights in the Study" | Lists the room, picks the lights and switches them with one `hb_set_many` call |
| "Is the front door locked?" | Reads the lock live with `hb_get_accessory` |
| "Turn off the Study lights every night at 23:00" | Switches them off once, so you can answer "always" to exactly that change, then creates a scheduled job that repeats it. See [Scheduled jobs](#scheduled-jobs) |
| "Switch the Den TV to HDMI 2" | Reads the TV's inputs, then sets `ActiveIdentifier` |

What the plugin adds to Hermes:

| Piece | Name | Does |
|---|---|---|
| Tool | `hb_list_accessories` | Lists accessories with room, current values and what can be set. Optional name or room filter. |
| Tool | `hb_get_accessory` | Reads one accessory live, with min, max, step and valid values. For a TV, also its inputs and speaker. |
| Tool | `hb_set` | Sets one characteristic (`On`, `Brightness`, `TargetTemperature`, ...). Takes a name or an id. |
| Tool | `hb_set_many` | Makes up to 20 changes in one call, such as every light in a room, with one result per change. |
| Hook | `pre_tool_call` | Has Hermes ask you before `hb_set` or `hb_set_many` changes anything. See [Safety](#safety). |
| Command | `/homebridge [filter]` | Quick status list in chat, grouped by room, without a model call. The filter is words from a name, type, room or bridge. |
| Skill | `hermes-homebridge:homebridge` | Characteristic names and values for lights, climate, blinds, locks, valves and TVs, checked against HAP-NodeJS, so the agent does not guess. |

The tools are in the `homebridge` toolset and show up once the plugin has a login or a URL. `hermes tools` in a terminal turns the toolset on or off per platform, for example off in Discord and on everywhere else.

## Requirements

- Homebridge with the Homebridge UI. Tested against Homebridge 2.4.0 and 2.6.0, UI 5.29.0 and UI 5.31.0.
- Homebridge in insecure mode, which accessory control in the UI needs anyway. It is on by default when Homebridge runs with `hb-service`. If it is off, turn on "Enable UI Accessory Control" in the Homebridge UI, under Settings > Startup & Environment, and restart Homebridge.
- A Homebridge UI user for Hermes, unless the UI runs without authentication (`auth` set to `none`). A non-admin user is enough, since the accessory API needs no admin rights. The plugin cannot enter 2FA codes, so the user can't have 2FA set up.
- Hermes Agent 1.1.0 or newer.
- The machine Hermes runs on can reach the Homebridge UI, usually on port 8581. For Hermes Desktop on its own, that machine is your computer.

## Install and set up

First create a user for Hermes in the Homebridge UI, under User Accounts. Skip this if the UI runs without authentication.

Then follow one of the two guides. Both give the same result:

- [In the Hermes app](#in-the-hermes-app): you use Hermes Desktop, or the Hermes Webapp in a browser. No terminal needed.
- [In a terminal](#in-a-terminal): you run the Hermes gateway on a server, in a container or for chat apps such as Telegram and Discord, or you prefer the command line.

The plugin runs where Hermes runs. If your app is connected to Hermes on another machine, the plugin is installed there, and that machine has to reach the Homebridge UI.

### In the Hermes app

1. Open **Hermes Market** in the sidebar (**Capabilities** in the classic layout) and stay on the Plugins tab.
2. Search for `homebridge`. If this plugin is in the list, press **Install** on it. If not, press **+** (**Install from Git**), paste the address below, press **Review repository** and then **Install**. Hermes marks a plugin installed this way as unverified, because it has not been through the catalog review.

   ```text
   https://github.com/movenstad/hermes-homebridge
   ```

3. Add the login. Skip this step if the UI runs without authentication. Open **Settings > Advanced > Tools & Keys** and choose the **Custom** tab. Under **Add a custom key**, add these two, one at a time:

   | Variable name | Value |
   |---|---|
   | `HOMEBRIDGE_USERNAME` | the Homebridge UI user |
   | `HOMEBRIDGE_PASSWORD` | that user's password |

   The **Set it up** button in the notification after the install opens the same page, but on the Tools tab. Homebridge is not listed there, so switch to **Custom**.
4. Open **Settings > Advanced > Plugins > hermes-homebridge**, fill in **Homebridge UI URL**, for example `http://192.168.1.50:8581`, and press **Save settings**. Use the address that opens the Homebridge UI in your browser. The classic layout has both pages directly under **Settings**, without **Advanced**.
5. Start a new chat and type `/homebridge`. You should see your accessories, one per line. Then ask for something, such as "Which lights are on?".

### In a terminal

Run these on the machine, or in the container, where Hermes runs. For a named Hermes profile, put `-p <profile>` right after `hermes` in every command.

1. Install the plugin and turn it on:

   ```bash
   hermes plugins install movenstad/hermes-homebridge --enable
   ```

   The installer asks for `HOMEBRIDGE_USERNAME` and `HOMEBRIDGE_PASSWORD` and stores them in the `.env` of your Hermes profile. Leave both empty if the UI runs without authentication. In a script, or anywhere else without an interactive terminal, it does not ask. Add the two lines to that file yourself then. `hermes config env-path` prints where it is.
2. Set the address of your Homebridge UI:

   ```bash
   hermes config set plugins.entries.hermes-homebridge.settings.url http://192.168.1.50:8581
   ```

3. Start a new chat (`/new` in a chat app) and type `/homebridge`. You should see your accessories, one per line.

A running gateway loads the plugin without a restart, and the installer then says "Gateway reloaded plugins". If you do not see that line and the chat does not know `/homebridge`, run `hermes gateway restart`.

### If it does not work

`/homebridge` says what is wrong. The usual causes:

- **It cannot reach Homebridge.** Without a URL the plugin tries `http://homebridge.local:8581`, and many machines cannot look up `.local` names. Set the URL with the IP address of the Homebridge machine.
- **The login fails.** Try the same user and password in the Homebridge UI. The user can't have 2FA set up.
- **`/homebridge` works, but the agent has no Homebridge tools.** Start a new chat, since a chat keeps the tools it started with.
- **The UI runs without authentication and nothing shows up.** Set the URL. The tools stay off until there is a login or a URL.

### Updating and removing

By default Hermes looks for plugin updates once a day and installs them. An update that adds tools or needs more access waits for you to run it. To update now, open the **...** menu in Hermes Market and choose **Update all**, or run:

```bash
hermes plugins update hermes-homebridge
```

A running gateway reloads the plugin here too. Start a new chat to use the new version.

To remove the plugin, open it in Hermes Market and press **Uninstall**, or run `hermes plugins remove hermes-homebridge`. That also deletes its settings, including the lists of hidden and read-only accessories. The login stays in `.env` until you delete it there.

### HTTPS

An `https://` URL is checked against the system's trusted certificates. The UI's built-in self-signed certificate (`ssl.selfSigned`) is not among them, so pick one of these:

- Trust that certificate. Copy `ssl-certs/certificate.pem` from the Homebridge storage folder (with `hb-service` that is `/var/lib/homebridge` on Linux and `.homebridge` in the home folder on macOS and Windows) to the machine Hermes runs on, and point `ca_file` at it. The certificate only names `localhost` and `127.0.0.1` unless you add the Homebridge host's name or IP under the UI's `ssl.selfSignedHostnames`, so do that first.
- Or skip the check with `verify_ssl` set to `false`. Traffic stays encrypted, but nothing proves it reaches your Homebridge.

In the app these are **Trusted certificate file** and **Verify HTTPS certificate**, under Settings > Advanced > Plugins > hermes-homebridge. In a terminal:

```bash
hermes config set plugins.entries.hermes-homebridge.settings.ca_file ~/homebridge-cert.pem
# or
hermes config set plugins.entries.hermes-homebridge.settings.verify_ssl false
```

## Settings

In the app, open Settings > Advanced > Plugins > hermes-homebridge. In a terminal, `hermes plugins config hermes-homebridge` shows every setting and lets you change it. `hermes config set` changes one, with `plugins.entries.hermes-homebridge.settings.` in front of the key.

| Name in the app | Key | Default | Meaning |
|---|---|---|---|
| Homebridge UI URL | `url` | empty | Homebridge UI address. Empty falls back to `HOMEBRIDGE_URL`, then `http://homebridge.local:8581`. |
| Allow unlock, open and disarm | `allow_unsecure_actions` | `false` | Allow unlocking, opening doors, garage doors and windows, and disarming. See Safety. |
| Verify HTTPS certificate | `verify_ssl` | `true` | Check the certificate of an `https://` URL. |
| Trusted certificate file | `ca_file` | empty | PEM certificate to trust for an `https://` URL, such as the UI's self-signed one. |
| Request timeout (seconds) | `timeout_seconds` | `25` | Seconds to wait for the Homebridge UI to answer a request, from 3 to 100. A number below 3 counts as 3, one above 100 as 100. Listing can be slow with many child bridges. |
| Hidden accessories | `accessory_denylist` | empty | Patterns for accessories hidden from Hermes. See Limiting what Hermes can see and change. |
| Only these accessories | `accessory_allowlist` | empty | When set, Hermes sees only accessories matching these patterns. |
| Read-only accessories | `read_only_accessories` | empty | Patterns for accessories Hermes can read but never change. `*` makes everything read-only. |

The login is kept apart from the settings, in the `.env` of your Hermes profile. In the app that is Settings > Advanced > Tools & Keys > Custom.

| Variable in your Hermes `.env` | Meaning |
|---|---|
| `HOMEBRIDGE_USERNAME` | The Homebridge UI user Hermes logs in as. Empty for a UI without authentication. |
| `HOMEBRIDGE_PASSWORD` | That user's password. |
| `HOMEBRIDGE_URL` | Homebridge UI address, used when the `url` setting is empty. |

`allow_unsecure_actions` and `verify_ssl` take `true` or `false` (`yes`/`no` and `on`/`off` work as well). Any other value, or a setting Hermes cannot read, stops the call with an error instead of falling back to a default, so a typo never turns on unlocking or turns off certificate checks. The same goes for a `timeout_seconds` that is not a number, and for the three lists, see Limiting what Hermes can see and change. Settings apply on the next tool call, without a restart.

## How it sees your home

### Rooms

Rooms come from the Accessories page of the Homebridge UI. The UI keeps a separate room layout for every UI user, so arrange the rooms while logged in as the user Hermes uses. Apple Home rooms are not visible to Homebridge and cannot be used.

With rooms set up, every accessory gets a `room`, `hb_list_accessories` takes `room="Study"`, and room names work in name filters (`study lights`, or `hb_set` on `study lamp`). Accessories you have not placed show up in the default room, as in the UI. A layout with only the default room counts as no rooms. Without rooms everything else works the same, except for `room:` entries in the three lists (see Limiting what Hermes can see and change).

### Names

Homebridge names an accessory after what its device plugin reports. Renaming it in Apple Home usually does not reach Homebridge, so the plugin cannot know that name. Two names do reach it, and the tools show them under `other_names` and accept them anywhere a name goes (folded TV inputs aside, see TVs):

- the Apple Home name, for accessories that report it back (`ConfiguredName`). TVs and their inputs always do, a few plugins add it to other accessories.
- a name set on the Homebridge UI's Accessories page, by the user Hermes logs in as.

To make an accessory answer to the name you use, rename it in the Homebridge UI while logged in as that user, or in the device plugin's settings.

### TVs

A TV is several accessories: the Television, its speaker and one Input Source per input. Listings show the Television and the speaker and fold the inputs into the Television, as the Homebridge UI does. `hb_get_accessory` on the Television lists every input with its identifier and name. A folded input can still be read and set by id or name, but a `query` does not find it.

An input is only folded while its Television is listed, in any room. If the accessory filter hides the Television, or an input belongs to no Television, the input shows as its own row.

### Several changes at once

`hb_set_many` takes a list of changes, each an accessory, a characteristic and a value. For "turn off the study lights" the agent lists the room, picks the lights and sends them in one call. The tool never picks accessories by room on its own, so an outlet or a fan in the same room is only switched when it is on the list.

- Every name is checked first. If one matches nothing or several accessories, nothing is written and you are not asked.
- Hermes asks you once, for the whole list (see Safety).
- Then the changes run one after another, in the order given. Each one gets its own result (`done`, `failed`, `unconfirmed`, `blocked`, `skipped_fault` or `not_started`), and one failure does not stop the rest. `failed` means refused or never sent, or that the device reports a fault after the write. `unconfirmed` means it may have been sent, but no clear answer came back (see Limits). `differs: true` means Homebridge shows another value than the requested one after the write, so the agent should not report it as done. `hb_set` uses the same flag.
- An accessory that reports a fault is skipped, since the write would likely not take effect.
- At most 20 changes per call. Each write makes the Homebridge UI reload every accessory, so the tool starts no new write once it has run for 260 seconds and reports the rest as `not_started`. With the 100 second limit on `timeout_seconds`, that normally leaves room for the last write inside Hermes' default 420 second limit for a tool call. The time you take to answer the card does not count.

### What the tools leave out

The tools leave out HAP plumbing: services the Homebridge UI hides too (Protocol Information, camera stream management and the like), binary `tlv8` characteristics such as the adaptive lighting transition setup, and homebridge-hue's `Resource` and `BrightnessChange`. `hb_get_accessory` still shows the last two. `StatusFault` 1 and a sensor's `StatusActive` false (the sensor reports it is not working) turn into a `fault: true` flag (`[fault, values may be stale]` in `/homebridge`) instead of a value on every row. `hb_get_accessory` still shows both values, and its `fault_note` says which one tripped.

## Safety

### Hermes asks before each change

Before `hb_set` or `hb_set_many` changes anything, Hermes shows you a card with the accessories and the new values. Nothing is sent until you approve it. If you say no, do not answer in time, or nobody is there to answer, nothing is sent. The Hermes settings further down can turn this off. Listing and reading never ask.

A list of changes gets one card. Changes with the same value share a line:

```text
Set On to off: Living Room Lamp, Kitchen Lamp
Set TargetPosition to 40: Study Blind
```

- `Will be refused, set ...` marks a change the plugin will not make, such as opening a window while that is not allowed. It stays refused for that call, also if you change the setting while the card is open. The other changes on the card still run.
- A list skips an accessory that reports a fault, and the card does not say so. The result does. If nothing in the list would be sent, there is no card.
- `Unlock, open or disarm, set ...` marks a change that needs `allow_unsecure_actions`, when you have turned that on.
- When two accessories have the same name, the room and the start of the id follow it: `Living Room Lamp (Lounge, 41ccfebc)`.
- The write goes to the accessory on the card, also if something is renamed while the card is open.
- The whole text has to fit in 300 characters, because chat apps cut off longer ones. The agent has to split a longer list into several cards. With short names, about 19 lamps fit on one. The classic terminal chat shows at most 10 rows of the text, and says so when it cuts the rest.

You can approve a change once, for the session, or always. A session or always answer covers exactly what the card showed: the same accessories, the same values, in the same order. Approving 30 percent on a blind does not approve 100 percent. Hermes keeps an always answer as a `plugin_rule:` line under `command_allowlist` in `config.yaml`. The line does not say which change it is for. Remove it and Hermes asks again.

Some Hermes settings skip the card. They apply to every tool, and the plugin cannot see them:

- Approval mode `off` (`approvals.mode`). `manual` and `smart` both still ask.
- YOLO mode: `/yolo` for one chat, or `hermes --yolo` and `HERMES_YOLO_MODE` for everything that Hermes process runs
- `hermes -z`, which approves everything by itself
- `approvals.cron_mode`, `approvals.single_query_mode` and `approvals.unattended_mode` set to `approve`, for scheduled jobs, `hermes chat -q`, and webhooks and other turns that no person started
- `delegation.subagent_auto_approve` set to `true`, for subagents

The unlock guard, the value checks and the lists of hidden and read-only accessories below still apply then, and after every approval too.

### Scheduled jobs

Nobody can answer a card while a scheduled job runs, so a job can only make changes you have already answered always to. To set one up, let the agent make the exact change once in the chat, answer always, and then have it create the job. The device changes at that moment too. A job that makes several changes has to send the same list in the same order. A job that only reads needs no approval.

If the job later sends another value or another accessory, or the accessory gets a new id because it was paired again, Hermes blocks the change and nothing happens. Approve the new change in the chat to fix it.

### What is refused

These are refused by default, in `hb_set_many` as well as `hb_set`:

- unlocking a lock
- opening a garage door
- opening a motorised door or window (accessory type Door or Window). Partly open counts as open, so any `TargetPosition` other than `0` is refused, also when the door is already further open.
- disarming a security system

The guard never stops locking, arming, closing a garage door or setting a door or window to `0`. One setting allows all of the above: **Allow unlock, open and disarm** in the app, `allow_unsecure_actions` in a terminal. If Hermes should open windows but never unlock a lock, turn it on and put the lock on the read-only list (see Limiting what Hermes can see and change).

```bash
hermes config set plugins.entries.hermes-homebridge.settings.allow_unsecure_actions true
```

The guard goes by the accessory type and characteristic that Homebridge reports. Hermes asks before these too, but the guard does not refuse them:

- Valves. Setting `Active` to `1` opens one, irrigation included.
- Blinds, curtains and shutters (type Window Covering).
- A door, garage door or lock that its device plugin exposes as a switch or another type. The plugin cannot tell what a switch controls.

If Hermes should not control one of those, put it in `read_only_accessories` or `accessory_denylist`.

Before anything is sent, every value is checked against what the accessory reports for that characteristic: its format and, when given, min, max, step and valid values. A value that does not fit is refused with an error saying what does. That includes fractions for whole-number characteristics (`0.9` for a lock) and text with a number in front (`0abc`), which the Homebridge UI would read as `0`, an unlock. These are refused even with `allow_unsecure_actions` on.

## Limiting what Hermes can see and change

Three optional lists choose which accessories Hermes can reach. All are empty by default, and then Hermes can reach everything.

| Setting | Effect |
|---|---|
| Hidden accessories (`accessory_denylist`) | Hidden from Hermes. They are left out of every listing, and every tool refuses them before any request reaches the accessory. |
| Only these accessories (`accessory_allowlist`) | When set, Hermes lists and reaches only these. An accessory added to Homebridge later stays out until you allow it. |
| Read-only accessories (`read_only_accessories`) | Hermes lists and reads these but never writes to them. A single `*` makes the whole plugin read-only. |

The deny list always wins over the allow list. The read-only list applies to what is left, and it is checked before the unlock guard, so `allow_unsecure_actions` does not open a read-only lock.

Each entry is a pattern. Upper and lower case do not matter, and `*` and `?` work as in shell globs. Every other character matches itself, brackets included. A pattern has to match the whole text, so `lamp` matches only an accessory named "lamp", while `*lamp*` matches every lamp.

- `room:Study` matches every accessory in that room, including ones you add there later. Rooms come from the Homebridge UI layout (see Rooms), so set them up before you use one here.
- `type:Lock Mechanism` matches by accessory type. The type as the UI shows it and the HAP spelling (`LockMechanism`) both work, and so does `type:Garage*`.
- Anything else matches any of an accessory's names (its name, the Apple Home name it reports back, the name set in the Homebridge UI) or its id from `hb_list_accessories`.

In the app, write the list with square brackets and double quotes. The app refuses single quotes and an empty box, so write `[]` to clear a list:

```json
["type:Lock Mechanism", "room:Study"]
```

In a terminal, put double quotes around the whole list and single quotes around each pattern:

```bash
hermes config set plugins.entries.hermes-homebridge.settings.accessory_denylist "['type:Lock Mechanism', 'room:Study']"
hermes config set plugins.entries.hermes-homebridge.settings.read_only_accessories "['*']"
```

Each command replaces the whole list. `hermes config unset` with the same key clears it. Without the brackets (`"type:Lock Mechanism, room:Study"`) the list works too, but Hermes warns that the setting should be a list, and a pattern cannot contain a comma.

Long lists are easier to read in `config.yaml`:

```yaml
plugins:
  entries:
    hermes-homebridge:
      settings:
        accessory_allowlist:
          - "*lamp*"
          - "room:Lounge"
        read_only_accessories:
          - "type:Thermostat"
```

Changes apply on the next tool call, without a restart. A list that is not set, or set to an empty list or empty text, filters nothing. Anything else must be valid: an empty entry (a doubled or trailing comma), an entry that is not text, a `room:` or `type:` with nothing after it, or a value that is not a list or text stops every call with an error that names the setting. A broken allow list never turns into "allow everything". `/homebridge` follows the same lists and marks read-only accessories with `[read-only]`.

Things to know:

- A `room:` entry in `accessory_denylist` or `read_only_accessories` that fits no room stops every call, since it would protect nothing. The error lists the rooms that do exist. Rooms are kept per UI user, so a new user for Hermes starts without any. An empty room is fine, as long as another room has an accessory in it. If you rename or delete a room in the Homebridge UI and an entry then fits no room, every call stops until you update the list. In `accessory_allowlist` such an entry lets nothing through, so it does not stop anything.
- `room:` and `type:` are the only prefixes. An entry with one other word, or nothing, before its first colon, such as `rooms:Study`, stops every call unless an accessory has that name. If a name has a colon in it, write `?` for the colon (`Lamp?Old`). Then the entry also stays valid while that accessory is missing. This is not checked while Homebridge returns no accessories at all.
- Any other name, a `type:` entry or an id that matches nothing gives no error, since an accessory can be missing for a while when its bridge restarts. The plugin cannot tell that from a typo, so check those entries yourself.
- Name patterns follow renames. Renaming an accessory in the Homebridge UI can move it into or out of a list. For entries that must not drift, use `room:`, `type:` or the accessory's id. An id can still change if the device is paired again or its bridge is reset. Homebridge UI 5.30.2 gave every accessory a new id. Ids you saved before that upgrade keep working in all three lists. In rare cases several accessories had the same old id. Such an entry hides or protects all of them, but in the allow list it adds none, so use the new id there.
- Two devices of the same model can have accessories with the same name, such as two plugs that each have an `Outlet 1`. The plugin tells them apart by serial number, so each gets its own room and UI name. If a device reports no serial number, or only the default one, that is not always possible, and a `room:` or name pattern can miss it. Use the accessory's id for those.
- A TV is several accessories: the Television, its speaker and one per input. Denying `Den TV` hides only the Television. `Den TV*` also covers the speaker when its name starts the same way. Inputs are often named after the port (`HDMI 1`). Once the Television is hidden, its inputs show in `hb_list_accessories` as their own rows, so check the list and add `type:Input Source` if you want them gone too.
- With a `room:` pattern or a name pattern in any of the lists, the plugin needs the Homebridge UI layout on every call, because a name pattern can match a name set in the UI. If it cannot read the layout, or the answer is not a list, the call fails instead of risking showing or changing something you hid or made read-only. Patterns that do not need the layout are `type:` patterns, accessory ids and a single `*`. With only those, a missing layout just means no rooms or UI names in the answers, and a hidden accessory is then not recognised by its UI name.
- The exact name of a hidden accessory is refused, even when it is also part of a visible accessory's name: with `Kitchen Lamp` hidden, asking for it never switches `Kitchen Lamp Fan`. If a visible accessory has that exact name too, Hermes uses the visible one.
- Hidden does not mean secret. Hermes cannot list, read or change a hidden accessory, but some facts about it still reach the agent. When the agent asks for a hidden accessory by name or id, the refusal names the accessory, the pattern that hides it and the setting. Listings say how many accessories are hidden (`hidden_by_filter`), and the room list still shows every room, including rooms whose accessories are all hidden. This is on purpose, so the agent can tell you why something is missing instead of looking for it.
- These lists guard this plugin's tools only. They do not limit the Homebridge UI user Hermes logs in as, and anything else with that user's password can still reach every accessory. Homebridge UI (checked in 5.29 and 5.31) has no per-accessory permissions for a UI user (a user is admin or not), so these lists are the only way to scope Hermes to some accessories.

## What the plugin does on your system

**Network:**
- It talks only to the Homebridge UI address you set (`http://homebridge.local:8581` when none is set). It calls no other service, sends no telemetry and never checks for updates. Hermes itself does that, see Updating and removing.

**Devices:**
- `hb_set` and `hb_set_many` change real devices: lights, locks, doors, garage doors, windows, blinds, valves, heating. Hermes asks you before each call, unless you answered always to that exact change or turned the question off in Hermes (see Safety). The unlock guard and the read-only list limit what can be approved at all.

**Credentials:**
- Hermes stores `HOMEBRIDGE_USERNAME` and `HOMEBRIDGE_PASSWORD` in the `.env` of your Hermes profile. The plugin reads them, and `HOMEBRIDGE_URL`, only through the secrets service of the Hermes plugin SDK, which knows which profile a call belongs to. The plugin has no fallback of its own. Hermes itself still reads the process environment in a single-profile setup, so variables set there keep working. If Hermes cannot read a secret, the call stops with an error.

**Login token**:
-  The token from the Homebridge UI stays in Hermes' memory and is never written to disk. The plugin logs in again before it expires.

**Files:**
- It reads the certificate file named in `ca_file`, when that is set, and nothing else outside its own code. It writes no files and keeps no state.

**Processes:**
- It runs no shell commands and starts no background processes. It makes no request until the agent calls one of its tools or you type `/homebridge`. Before `hb_set` and `hb_set_many` it looks up the accessories to show you what will change, also when you then say no.
- Hermes tells the plugin about every tool call, as it does with any plugin that uses this hook. The plugin looks at the tool's name and ignores all but its own two that write.

On an `http://` URL nothing is encrypted: the Homebridge UI password, the login token, accessory data and every command cross the network as plain text. That is the UI's default and fine on a home LAN you trust. Anywhere else (a shared network, a VPN you do not control, across the internet), use an `https://` URL (see HTTPS).

The plugin also guards the connection on its own:

- A URL with a user name or password in it (`http://user:pass@host`) is refused. Put the login in `HOMEBRIDGE_USERNAME` and `HOMEBRIDGE_PASSWORD` instead.
- Redirects are refused, so the login token never goes to another address. The UI API never redirects. If something in front of it does, for example a proxy sending `http` to `https`, set the URL it redirects to.
- An answer larger than 8 MiB is refused. The accessory list is the largest answer, at about 2 KB per accessory.
- When a bridge refuses the Homebridge pin, the UI's error text has that pin in it. The plugin names the bridge and leaves the pin out. Anything else in the UI's error texts with the shape of a pin (`123-45-678`) is masked.

## Limits

- When Homebridge is stopped, restarting or unreachable from the UI, the UI answers with an empty accessory list and no reason. Every tool and `/homebridge` then say so, and nothing is written. Check in the UI that Homebridge is running, and open its Accessories page. After six failed reads in a row the UI forgets the bridge, and opening that page makes it search again. Restarting Homebridge from the UI does too. Then try again. The UI's log may show why, but by default it leaves out most connection problems.
- Before a change, Homebridge has 20 seconds to log Hermes in, list its accessories and send the rooms. If that takes longer, nothing is written and the answer says so. A home that is always that slow can be read but not changed. The reason is a limit in Hermes: a plugin that takes 30 seconds at this point (the default of `plugins.hook_callback_timeout`) makes it block every tool for a minute. Do not set that below 20.
- HAP accessories only. Matter-only accessories are not in the REST API's control path.
- No push events yet. Hermes reads state when asked, or on a cron schedule.
- HomeKit's "No Response" only shows when one accessory is read or written, and only with Homebridge UI 5.30.0 or newer. `hb_get_accessory`, `hb_set` and `hb_set_many` then name the characteristics that did not answer in `not_responding`. The values shown for them are not current: they are old, or a HomeKit default such as 0 or `false`. The UI's accessory list does not say what did not answer, so `hb_list_accessories` and `/homebridge` can show such a value without a warning. Read the one accessory when it matters.
- UI versions before 5.30.0 do not pass "No Response" on at all. There, and in listings, only devices whose plugin sets `StatusFault`, such as homebridge-hue for unreachable bulbs, or a sensor's `StatusActive`, stand out, with the `fault` flag.
- When a device plugin refuses a value, the Homebridge UI still answers as if the write went well. With UI 5.30.2 or newer the plugin sees that the value was not read back and reports `unconfirmed`. Before that, the result can be a success with `differs: true`, or a plain success if the accessory already showed the requested value.
- A refused command to a write-only characteristic, such as a TV's `RemoteKey`, cannot be told from one that worked. There is no value to compare.
- HAP-NodeJS starts `StatusActive` as false. A plugin that adds it and never sets it would show a working sensor as faulted. No such plugin is known.
- Read-backs (`now` from `hb_set`, and `hb_get_accessory`) are Homebridge's view of the device. A device plugin that polls slowly (Wiz and other Wi-Fi bulbs, cloud plugins) can report the new value before the device has actually changed, or miss a change made elsewhere.
- The login token lasts as long as the UI session timeout (8 hours by default). The plugin logs in again by itself. A read whose token is rejected is retried once after a new login. A write never is: it fails with a note that it was not sent (the UI refuses a bad token before it runs the write), and the next call logs in again.
- If a write may have been sent but no clear answer came back, the result is `unconfirmed: true` instead of `success`. That covers a timeout, a dropped connection, a broken answer, an HTTP 5xx (also from a proxy), a Homebridge UI that got no answer from the bridge, a characteristic that did not respond after the write, a value the device plugin refused (UI 5.30.2 or newer) and an unexpected error in the plugin. The device may or may not have changed. Read it before sending the write again. The plugin never sends it again on its own.
- A bridge that refuses the connection from the Homebridge UI looks the same as one that answers too late, so that write is `unconfirmed` too, although it never arrived.

## Development

Conventions for contributors and coding agents are in `AGENTS.md`, the roadmap in `docs/PLAN.md`.

```bash
PYTHONPATH=<hermes-agent checkout> python -m pytest   # runs against a fake Homebridge API in tests/
hermes plugins validate . --require-sdk
hermes plugins doctor . --ci
```

The tests need `pytest`, `pydantic` and a hermes-agent checkout, version 1.1.0 or newer, for the plugin SDK (`hermes_sdk`). Hermes itself does not have to be installed for them.

CI runs the same three on every pull request: pytest on Python 3.11 to 3.14, and the plugin checks, all against a pinned hermes-agent commit.

`tests/fake_homebridge.py` copies the request handling of homebridge-config-ui-x 5.29 (password and no-auth login, 2FA refusal, Bearer auth, the accessory list, room layouts, and the PUT type checks). It can also switch to the accessory ids of UI 5.31 and the status it sends per characteristic, with devices that do not answer or refuse a value. It can serve HTTPS with `tests/tls/`, a throwaway self-signed certificate for `localhost` made only for these tests. Tests can also make it answer with redirects, JSON of the wrong shape or oversized bodies, answer as if insecure mode is off, answer late, cut an answer off or drop the connection. The tests run the plugin in the SDK's offline host, which hands it settings and credentials. They never come from environment variables.

## License

MIT, see [LICENSE](LICENSE).
