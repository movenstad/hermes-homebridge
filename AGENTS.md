# AGENTS.md

Notes for coding agents (and people) working on hermes-homebridge. Read `README.md` for what
the plugin does and `docs/PLAN.md` for what is next.

## What this is

A Hermes Agent plugin that reads and controls Homebridge accessories through the Homebridge UI
(homebridge-config-ui-x) REST API. Built on the Hermes plugin SDK (`hermes_sdk`). Apart from that
and `pydantic`, which Hermes ships, Python standard library only.

| File | Role |
|---|---|
| `__init__.py` | Exports `plugin`, where Hermes looks for it |
| `homebridge/settings.py` | `Settings`: plugin settings and secrets, read on every call |
| `homebridge/client.py` | HTTP client and `connect(settings)`: login (password or no-auth), token reuse, TLS, no redirects, size cap, JSON shape checks, error messages |
| `homebridge/accessory.py` | `Accessory`: one service from the API, its values, names, fault, list and detail forms |
| `homebridge/accessory_filter.py` | `AccessoryFilter`: the deny, allow and read-only patterns; no I/O |
| `homebridge/home.py` | `Home`: one call's accessories and rooms, with the filter applied; `find` one by name, `select` by room or query |
| `homebridge/write.py` | `write()`: the only PUT, with name matching, coercion, checks against the characteristic's limits, the guard and the read-back; `describe()`, the fields every change result shares |
| `homebridge/batch.py` | `write_batch()`: several changes in one call, names resolved first, one `write()` each |
| `homebridge/approval.py` | What Hermes asks the user before a tool that writes: ids in place of names, the text on the card, what an answer covers, the 20 second limit. No writes |
| `homebridge/tools.py` | `plugin`: the tools with the text the model sees, the two approval hooks, `/homebridge` and the skill; one error path for all tools |
| `plugin.yaml` | Manifest: version, tools, hooks, env, settings schema |
| `skills/homebridge/SKILL.md` | How the agent should use the tools, characteristic values |
| `tests/fake_homebridge.py` | Fake Homebridge UI API, mirrors homebridge-config-ui-x 5.29; `upgrade()` switches to the ids and the `status` per characteristic of 5.31 |
| `tests/test_plugin.py` | Behaviour tests against the fake |
| `tests/tls/` | Throwaway self-signed certificate for `localhost`, tests only |
| `assets/banner.jpg` | 1200x600 banner for the README and the catalog card |
| `docs/PLAN.md` | Roadmap |
| `GLOSSARY.md` | The words this project uses (accessory, home, room, write, guard, approval) |

Hermes needs `plugin.yaml` and `__init__.py` at the root. All other plugin code goes in
`homebridge/`.

## Commands

```bash
PYTHONPATH=<hermes-agent checkout> python -m pytest -q   # needs pytest and pydantic
hermes plugins validate . --require-sdk                  # needs a hermes CLI
hermes plugins doctor . --ci
```

The tests import `hermes_sdk` from a hermes-agent checkout, 1.1.0 or newer. It does not have to
be installed for them. Without a hermes CLI, run the last two from a throwaway hermes-agent
checkout with a temporary `HERMES_HOME`. Run them whenever `plugin.yaml` or a declaration in
`homebridge/tools.py` changes. `hermes plugins manifest .` updates `provides_tools` and
`provides_hooks`. The PyPI release of
hermes-agent has no `hermes_sdk` yet. Install a checkout with `uv sync --frozen` on
Python 3.14: its dependencies are pinned for 3.14 only, and a plain `pip install` from git
can fail to resolve them.

CI (`.github/workflows/ci.yml`) runs all three on every pull request and push to `main`:
pytest on Python 3.11 to 3.14, then validate and doctor, all against the hermes-agent commit in
`HERMES_AGENT_REF`. Bump that commit in its own PR when you want checks against a newer Hermes.

## Workflow

- One branch and one pull request per change. Never commit to `main`.
- Semantic commit messages and PR titles: `feat:`, `fix:`, `docs:`, `chore:`, `test:`.
- Bump `version` in `plugin.yaml` in each PR that changes behaviour: minor for `feat`, patch
  for `fix`.
- Update `README.md`, the skill and `docs/PLAN.md` in the same PR as the behaviour they describe.
- PR body: what changes, then how it was verified. Say plainly what was not tested live.
- An installed plugin picks up a code change with `hermes plugins update hermes-homebridge`. A
  running gateway reloads it, and new chats use the new code. A chat that is already open keeps
  the old tools.

## No personal data

Nothing from a real installation goes into code, tests, docs, commits or PR text: no IP
addresses, hostnames, bridge names or MACs, accessory or room names, people's names, or values
copied from real devices. Use the made-up examples already in the repo:

- URL `http://192.168.1.50:8581`, bridge `Homebridge 1A2B`, MAC `0E:11:22:33:44:55`
- rooms `Lounge` and `Study`, accessories `Living Room Lamp`, `Kitchen Lamp`, `Den TV`

Before each commit, read the staged diff with this in mind. When describing a live check,
say what kind of setup it was (Homebridge and UI versions, plugin type), not whose.

## Rules for the code

- Every tool that writes goes through the approval: add it to `WRITING_TOOLS` in `approval.py` and
  put every change it makes on the card. A new tool fails
  `test_every_tool_only_reads_or_asks_first` until that is decided. A change the card marks as
  refused is not sent by that call, whatever changes in between (`shown_refused()`). The two hooks
  run for every tool call in Hermes, so they return at once for other tools and never raise, and a
  lookup gives up after 20 seconds. A hook that takes 30 seconds (the default of
  `plugins.hook_callback_timeout`) makes Hermes block every tool for a minute.
- Ground every assumption about Homebridge in source: homebridge-config-ui-x, hap-client and
  HAP-NodeJS at the versions in the README. Note the file in a comment or the PR when it
  matters. Do not guess value meanings; HAP-NodeJS `CharacteristicDefinitions.ts` has them.
- When the plugin starts relying on more API behaviour, teach `tests/fake_homebridge.py` the
  same behaviour first, copied from the UI source, then test against it.
- Of Hermes, import only the public `hermes_sdk`, also in helpers, type hints and fallbacks.
  `validate --require-sdk` refuses anything else, and the Hermes catalog runs that check.
- A tool's signature, docstring and `Field` descriptions are what the model sees. Hermes refuses
  arguments that do not fit the signature before the tool runs, so do not check types again. An
  argument that can be left out also takes `None`, since models send null for it.
- Tools return a JSON string and never raise into the agent loop (`_answer`). Expected problems
  become `{"error": ...}` with a hint at the fix (which setting, which command).
- Settings and secrets are read on every call through `Settings`, so config changes apply
  without a restart. Secrets come from `HOMEBRIDGE_USERNAME` / `HOMEBRIDGE_PASSWORD` only;
  never log or return them. Hermes hands out only names that `plugin.yaml` declares.
- Report Homebridge's view honestly: read-backs can be stale, `fault: true` means values may be
  old, and `not_responding` names what did not answer (HomeKit "No Response"). Only reads of one
  accessory and write answers can show that, from UI 5.30.0. A missing `status` on a read is never
  a problem. The values of what did not answer can be HomeKit defaults, so do not call them the
  last known ones. Do not explain single HAP status codes.
- Every write goes through `write()` in `write.py` (`write_and_read_back()` is the same write,
  returning the updated accessory too), which holds the unlock/open/disarm guard
  (`_UNSECURE_WRITES`, `_OPENING_SERVICES`). A new write path (a scene) goes through
  `write_batch()` or calls `write()` per accessory. Never send a PUT from anywhere else.
- Pick accessories through `Home` (`find`, `select`), so a name or a room means the same thing
  in every tool, and the accessory filter covers every tool without code of its own. Build the
  `Home` with `AccessoryFilter.from_settings()`. Read service data through `Accessory`, not
  from the raw dict.
- Output is read by a model: leave out noise (see `_INTERNAL_*`, `_LIST_SKIP`, left-out service
  types in `accessory.py`), keep field names stable, report booleans as true/false.
- Optional extras (rooms, UI names) must not break the basics. If the layout request fails,
  listing and switching still work. The one exception: while the accessory filter has a
  `room:` or name pattern (a name pattern can match a UI name), a failed or wrong-shaped layout
  request fails the call, so nothing hidden or read-only by room or UI name slips through. For
  the same reason a deny or read-only `room:` entry that fits no room stops the call
  (`AccessoryFilter.check()`).
- Settings fail closed. A setting Hermes cannot read, a true/false setting that is not true or
  false, a timeout that is not a number, or a filter list that is not valid raises
  `SettingsError` and stops the call. Never fall back to a default for a setting that guards
  something.

## Writing style for docs and the skill

Plain words and short sentences. No em dashes. Say what the user or agent should do, and say
what is not known instead of guessing.

In `README.md`, keep each paragraph and list item on one line. The Hermes marketplace shows
the README from the pinned commit and keeps every line break, so a wrapped paragraph breaks
mid-sentence there. It also drops raw HTML, which is why the banner is an `<img>` tag: GitHub
shows it, and the marketplace shows the catalog `image` instead.

## Agent skills

### Issue tracker

Issues live in GitHub Issues for `movenstad/hermes-homebridge`, used through the `gh` CLI. See
`docs/agents/issue-tracker.md`.

### Triage labels

The five default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`,
`wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root, created only when needed.
See `docs/agents/domain.md`.
