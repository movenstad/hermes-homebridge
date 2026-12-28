# Glossary

Words this project uses with one meaning. Code, tests, docs and issues use them this way.

**Accessory**: one service from `GET /api/accessories`, as the plugin shows it, together with
the room and UI name the layout gives it. A lamp is one accessory. A TV is several: the
Television, its speaker and each input (listings fold the inputs, see Folded). The
`Accessory` class in `homebridge/accessory.py`.
_Avoid_: device (one device can be several accessories), service (only for the raw HAP term).

**Old id**: the id an accessory had before Homebridge UI 5.30.2 (`legacyUniqueId`). It still finds
the accessory and still works in the accessory filter. When several accessories had the same one,
it finds none of them and adds none to the allow list, but still hides or protects them all.
Answers always carry the current id.

**Characteristic**: one value of an accessory, by its HAP type name, such as `On`,
`Brightness` or `LockTargetState`.

**Home**: the accessories as one tool call sees them, with their rooms. Read once per call, and
twice more before a call that writes, for the approval. Finding one accessory by name and
selecting several by room or query both happen here. The
`Home` class in `homebridge/home.py`.

**Room**: a room from the Homebridge UI layout of the UI user Hermes logs in as. Apple Home
rooms never reach Homebridge. A layout with only the default room has no rooms.

**UI name**: the `customName` an accessory was given on the Homebridge UI's Accessories page.

**Configured name**: the `ConfiguredName` characteristic, which Apple Home writes back when an
accessory is renamed there (TVs and their inputs always have it).

**Other names**: the configured name and the UI name, when they differ from the service name.
Each one finds the accessory.

**Fault**: `StatusFault` is 1, or a sensor's `StatusActive` is false (a missing `StatusActive`
is no fault). The other values may be stale. The device reports this itself, so no fault does not
prove that it answers. A `StatusActive` that did not answer is no fault. See Not responding.

**Not responding**: a characteristic that did not answer when Homebridge read it, HomeKit's "No
Response". Named in `not_responding` when one accessory is read or written, from Homebridge UI
5.30.0. Listings never show it. Any value shown for it is not current: it is an old value or a
HomeKit default. Separate from Fault.

**Differs**: the read-back of a write has a value, and it is not the requested one. This does not
change the result (a success, or `done` in a batch, unless there is a fault), since a slow accessory
may be on its way. It is still not to be reported as done.

**Write**: setting one characteristic on one accessory and reading it back, through `write()` in
`homebridge/write.py`. Every write goes through it. The value is checked against the
characteristic's format and limits first. A value that does not fit is never sent.

**Unconfirmed**: a write that may have reached Homebridge without a clear answer coming back: a
timeout, a dropped connection, a broken answer, an HTTP 5xx, a bridge that did not answer the
Homebridge UI, a 2xx without the updated accessory, a written characteristic that is not
responding or (from UI 5.30.2) was not read back, or an unexpected error in the plugin. The
plugin cannot say whether the device changed. Not a success and not a failure. Never sent again
on its own.

**Failed**: a change that was refused or never sent. In a batch also a write after which the
device reports a fault.

**Change**: one characteristic and the value to set it to, on one named accessory. A write
carries out one change.

**Batch**: an ordered list of changes made in one tool call. The accessories are named one by
one; a batch never picks them by room or query. Every name is resolved before anything is
written, and each change gets its own outcome.
_Avoid_: bulk, group, scene (a scene is a saved, named batch).

**Guard**: the refusal to unlock, open or disarm unless the user turned on
`allow_unsecure_actions`. Opening means opening a garage door, or setting a Door or Window to
any position other than 0. Blinds and valves are not guarded. Part of every write.

**Approval**: the user's yes to a tool call that writes, given to Hermes before the tool runs.
Hermes asks with a **card**, which lists the changes. The plugin only says what the card shows and
what an answer covers (`homebridge/approval.py`). A session or always answer covers the same
changes in the same order and nothing else. Not the Guard: the guard refuses without asking, and an
approval does not get past it.
_Avoid_: confirmation (that is asking in the chat).

**Accessory filter**: the user's three lists of patterns (`accessory_denylist`,
`accessory_allowlist`, `read_only_accessories`), built from the settings for each call. `Home`
applies it, and `write()` refuses what it makes read-only. A deny or read-only entry for a room
that does not exist, or an entry with an unknown prefix that is no name either, stops the call.
The `AccessoryFilter` class in `homebridge/accessory_filter.py`.

**Hidden**: excluded by the accessory filter's deny or allow list. A hidden accessory is left
out of every listing and refused by every tool. Not secret: a refusal names it and the
pattern, and listings count hidden accessories.
_Avoid_ for the UI's own hidden services (Protocol Information and the like): those are left
out, not hidden. Avoid it for folded TV inputs too.

**Folded**: a TV input left out of listings because its Television is listed, which lists it
under `inputs`. Not hidden. It is still found by id and name and does not count toward
`hidden_by_filter`. An input whose Television is not listed (hidden by the filter, or none
on the same accessory and bridge) is not folded.

**Read-only**: visible, but matched by `read_only_accessories`, so it is never written to.

**Connection**: the client for the current settings, with its login token and TLS setup, from
`connect()` in `homebridge/client.py`. Shared by calls with the same settings. It refuses
redirects and answers over 8 MiB.
