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
        "a fault (often unreachable), so its values may be stale. Use it to answer 'what is "
        "on', 'what is the temperature', 'which lights are on in the office', or to find the "
        "name or id before hb_set."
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
        "unfamiliar characteristic, or when a fresh reading matters. For a Television it also "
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
        "3 auto, TargetPosition=0-100 (blinds), RotationSpeed=0-100, Active 0/1 (power for fans, "
        "purifiers, heater coolers, TVs; opens valves), ActiveIdentifier (TV input), RemoteKey, "
        "Mute/VolumeSelector (TV speaker), LockTargetState 1 lock/0 unlock, TargetDoorState "
        "1 close/0 open. Call once per characteristic. Unlocking, opening garage doors and "
        "disarming alarms are blocked unless the user allowed them."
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
                "description": "New value. Booleans for On, numbers for levels and states.",
            },
        },
        "required": ["accessory", "characteristic", "value"],
    },
}
