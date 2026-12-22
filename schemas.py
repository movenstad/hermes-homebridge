"""Tool schemas: what the model sees."""

HB_LIST_ACCESSORIES = {
    "name": "hb_list_accessories",
    "description": (
        "List the smart home accessories exposed by the user's Homebridge server (HomeKit "
        "accessories: lights, switches, outlets, sensors, thermostats, locks, fans, blinds). "
        "Each row has the accessory id, name (plus other_names: the Apple Home or Homebridge UI "
        "name, when those differ), type, room, current values (On, Brightness, "
        "CurrentTemperature, ...) and the characteristics that can be set. The answer lists the "
        "room names under 'rooms' when rooms are set up. 'fault': true means the device reports "
        "a fault (StatusFault, often unreachable) or a sensor reports it is not working "
        "(StatusActive false), so its values may be stale. 'read_only': true means the "
        "user allows reading it but never changing it. The user can hide accessories from "
        "Hermes; 'hidden_by_filter' counts them. TV inputs are folded into their Television and "
        "not listed as rows. hb_get_accessory on the Television lists them under 'inputs'. Use "
        "it to answer 'what is on', 'what is the temperature', 'which lights are on in the "
        "office', or to find the name or id before hb_set."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "Optional filter on any name, type, room or bridge, case-insensitive, all words "
                    "must match (for example 'office lights', 'lightbulb', 'temperature sensor')."
                ),
            },
            "room": {
                "type": "string",
                "description": (
                    "Optional exact room name (case-insensitive) from the Homebridge UI layout. "
                    "Only accessories in that room are listed."
                ),
            },
        },
        "required": [],
    },
}

HB_GET_ACCESSORY = {
    "name": "hb_get_accessory",
    "description": (
        "Read one Homebridge accessory live from the device, with every characteristic, its "
        "current value, format, unit, min/max/step and valid values. Use it before setting an "
        "unfamiliar characteristic, or when a fresh reading matters. not_responding names the "
        "characteristics that did not answer (No Response in Apple Home), so their values are "
        "not current. Listings cannot show this. For a Television it also "
        "lists its inputs (identifier and name, for ActiveIdentifier) and its speaker."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "accessory": {
                "type": "string",
                "description": "Accessory id from hb_list_accessories, or its name.",
            },
        },
        "required": ["accessory"],
    },
}

HB_SET = {
    "name": "hb_set",
    "description": (
        "Control a Homebridge accessory by setting one HomeKit characteristic. Examples: "
        "On=true/false (lights, switches, outlets, fans), Brightness=0-100, Hue=0-360, "
        "Saturation=0-100, ColorTemperature=140-500 (mired), TargetTemperature (always "
        "celsius, convert from fahrenheit), TargetHeatingCoolingState 0 off/1 heat/2 cool/"
        "3 auto, TargetPosition=0-100 (blinds, doors, windows; 0 closed), RotationSpeed=0-100, "
        "Active 0/1 (power for fans, purifiers, heater coolers, TVs; opens valves), "
        "ActiveIdentifier (TV input), RemoteKey, Mute/VolumeSelector (TV speaker), LockTargetState "
        "1 lock/0 unlock, TargetDoorState 1 close/0 open. Call once per characteristic; for "
        "several changes at once (a room's lights) use hb_set_many. Unlocking, opening doors, "
        "garage doors or windows, and disarming alarms are blocked unless the user allowed them. "
        "Read-only accessories are always blocked. "
        "error means the change was refused or never sent. unconfirmed: true means it may have "
        "been sent and no clear answer came back, or the device refused it or did not respond. "
        "The accessory may have changed: read it before sending it again. differs: true means the "
        "read-back does not show the requested value, so do not report the change as done. "
        "not_responding names characteristics that did not answer, so their values are not current."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "accessory": {
                "type": "string",
                "description": (
                    "Accessory id from hb_list_accessories, or any of its names (name or "
                    "other_names). A room word can narrow a name ('office lamp')."
                ),
            },
            "characteristic": {
                "type": "string",
                "description": "HomeKit characteristic type, for example On, Brightness, TargetTemperature.",
            },
            "value": {
                "type": ["boolean", "number", "string"],
                "description": "New value. Booleans for On, numbers for levels and states. Must fit the "
                               "characteristic's format, min, max, step and valid values.",
            },
        },
        "required": ["accessory", "characteristic", "value"],
    },
}

HB_SET_MANY = {
    "name": "hb_set_many",
    "description": (
        "Make several changes in one call, for example turn off every light in a room. Find the "
        "accessories with hb_list_accessories first (room or query) and name each one here; "
        "this tool does not pick accessories by room. Characteristics and values are the same "
        "as for hb_set. If any name matches nothing or several accessories, nothing is written "
        "and the problems come back. Otherwise the changes run in order, each with its own "
        "result: status done, failed (refused or never sent, or fault: true when the device "
        "reports a fault after the write), unconfirmed (it may have been sent, but no clear "
        "answer came back, or the device refused it or did not respond, so the accessory may have "
        "changed; read it before sending it again), blocked (unlock/open/disarm not allowed, or "
        "read_only: true for an accessory the user made read-only), skipped_fault "
        "(the device reports a fault, so no write was sent) or not_started (time ran out; send "
        "those again). differs: true means the read-back does not show the requested value, "
        "so do not report that change as done. not_responding names characteristics that did not "
        "answer, so their values are not current. "
        "At most 20 changes per call."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "changes": {
                "type": "array",
                "minItems": 1,
                "maxItems": 20,
                "description": "The changes, run in this order.",
                "items": {
                    "type": "object",
                    "properties": {
                        "accessory": {
                            "type": "string",
                            "description": "Accessory id from hb_list_accessories, or any of its names.",
                        },
                        "characteristic": {
                            "type": "string",
                            "description": "HomeKit characteristic type, for example On, Brightness.",
                        },
                        "value": {
                            "type": ["boolean", "number", "string"],
                            "description": "New value.",
                        },
                    },
                    "required": ["accessory", "characteristic", "value"],
                },
            },
        },
        "required": ["changes"],
    },
}
