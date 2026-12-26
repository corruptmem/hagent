# HA entities of an agent

An agent can make its own entities in Home Assistant (HA). This document lists each
kind of entity and each option of HA. For each option it says if hagent supports it,
or why not (TASK-272, TASK-275).

`docs/design-machine.md` sections 5.3 to 5.3.2 give the routes and the rules.
`docs/link.md`, "Kinds of revision 21" and "The light of revision 22", gives the exact
values.

## Terms

| Term | Meaning |
|---|---|
| Output | An HA entity that shows a value of the agent. A person cannot change it. |
| Input | An HA entity that a person or an automation changes. The agent gets each change. |
| Action | A call that a person or an automation makes in HA, for example `light.turn_on`. |
| Option | A property that the code of an HA entity can set. In HA Core it is an attribute with the prefix `_attr_`. |
| Field | The name of an option in the spec or in the value of hagent. |

The options come from HA Core 2026.10.4 and 2026.11.1. For a light, they also come from
HA Core 2026.12.3.

## Kinds

| HA kind | Output | Input |
|---|---|---|
| `sensor` | yes | no: HA has no control for it |
| `binary_sensor` | yes | no: HA has no control for it |
| `event` | yes | no: a `button` input gives a press to the agent |
| `image` | yes | no: HA has no control for it |
| `device_tracker` | yes | no: HA has no control for it |
| `fan` | yes, read-only | yes |
| `todo` | yes, read-only | yes |
| `climate` | no: a `sensor` shows a temperature with no control that does nothing | yes |
| `light` | no: HA permits `light.turn_on` for each light, so a light with no control would show a control that always fails. Use a `binary_sensor` or a `sensor` | yes |
| `date`, `time`, `datetime` | no: a `sensor` with the device class `date` or `timestamp` shows them. For a time of day, use a text `sensor` | yes |
| `button`, `select`, `number`, `text`, `switch` | no: a `sensor` or a `binary_sensor` shows the value | yes |

## Options of each entity

| HA option | hagent | Field or reason |
|---|---|---|
| `name`, `icon` | supported | `name`, `icon`. |
| `device_info` | supported | `device`. See "Options of a device". |
| `available` | supported for an output | `{"available": false}` in place of a value. An input is available while the link is up. |
| `extra_state_attributes` | supported for an output | `attributes` next to the value. An input has none: a person changes the value only. |
| `entity_category` | supported | `entity_category`: `diagnostic`, and `config` for an input. HA permits no `config` for an entity with no control. |
| `entity_registry_enabled_default` | supported | `enabled_default`. |
| `entity_registry_visible_default` | supported | `visible_default`. |
| `attribution` | supported | `attribution`. |
| `assumed_state` | supported for an input | `assumed_state`. HA uses it only for the control of an entity, and an output has none. |
| `state`, `is_on`, `unique_id`, `has_entity_name`, `supported_features`, `capability_attributes` | not a field | hagent makes them from the key, the spec and the value. |
| `should_poll` | left out | The link sends each change, so HA never polls. |
| `force_update` | left out | It writes the same state again. The app sends no confirmation to HA. An `event` output is the way to report the same thing two times. |
| `entity_picture` | left out | The browser of each person would load a URL that the agent chose. An `image` output shows a picture with a check of its content. |
| `translation_key`, `translation_placeholders` | left out | They name texts in the files of an integration. An agent has no such files. |

## Options of one kind

### Outputs

| Kind | HA option | hagent | Field or reason |
|---|---|---|---|
| `sensor` | `native_value` | supported | `value`: a number, a text, one of `options`, a date or a time. |
| `sensor` | `native_unit_of_measurement` | supported | `unit`. |
| `sensor` | `device_class` | supported | `device_class`, also `date`, `timestamp` and `uptime`. |
| `sensor` | `state_class` | supported | `state_class`, also `measurement_angle`. |
| `sensor` | `options` | supported | `options`. |
| `sensor` | `last_reset` | supported | `last_reset` next to the value, for the state class `total`. |
| `sensor` | `suggested_display_precision` | supported | `suggested_display_precision`. |
| `sensor` | `suggested_unit_of_measurement` | supported | `suggested_unit`. |
| `sensor` | `unit_of_measurement` | not a field | HA makes it from the other units. |
| `sensor` | `uptime_drift_tolerance` | left out | HA ignores small changes of the start time with its default value. |
| `binary_sensor` | `is_on` | supported | `value`. |
| `binary_sensor` | `device_class` | supported | `device_class`. |
| `event` | `event_types` | supported | `event_types`. |
| `event` | `device_class` | supported | `device_class`. |
| `event` | the attributes of an event | supported | `attributes` next to the value. |
| `image` | `content_type`, `image_last_updated` | supported | The app reads the type from the bytes and stores the time. |
| `image` | `image_url` | left out | HA would load a URL that the agent chose. The agent sends the bytes. |
| `image` | an SVG image | left out | An SVG image can hold a program. |
| `device_tracker` | `latitude`, `longitude`, `location_accuracy` | supported | `latitude`, `longitude` and `accuracy` of the value. |
| `device_tracker` | `in_zones` | supported | `in_zones` of the value. |
| `device_tracker` | `source_type` | supported | `source_type`. |
| `device_tracker` | `location_name` | left out | HA deprecated it. Use `in_zones`. |
| `device_tracker` | `battery_level` | left out | HA deprecated it. Use a `sensor` with the device class `battery`. |
| `device_tracker` | `hostname`, `ip_address`, `mac_address` | left out | They belong to a network scanner. HA would join the entity to the device of another integration with the same address. |
| `fan` | the options of the `fan` input | supported | The same fields, with no control. |
| `todo` | `todo_items` | supported | `value`: the full list, with no control. |

### Inputs

| Kind | HA option | hagent | Field or reason |
|---|---|---|---|
| each but `button` | the value (`native_value`, `is_on`) | supported | `initial` for the first value. `climate`, `fan`, `light` and `todo` have no `initial`: the agent sets the value with a write. |
| `button` | `device_class` | supported | `device_class`. |
| `switch` | `device_class` | supported | `device_class`. |
| `select` | `options`, `current_option` | supported | `options` and the value. |
| `number` | `native_min_value`, `native_max_value`, `native_step` | supported | `min`, `max`, `step`. |
| `number` | `native_unit_of_measurement`, `device_class`, `mode` | supported | `unit`, `device_class`, `mode`. |
| `number` | `min_value`, `max_value`, `step`, `value`, `unit_of_measurement` | not a field | HA makes them from the native options. |
| `text` | `native_min`, `native_max`, `mode`, `pattern` | supported | `min`, `max`, `mode`, `pattern`. The mode `password` hides only the text field: the state and the history in HA hold the text. |
| `date`, `time`, `datetime` | `device_class` | left out | HA has no device class for them. |
| `climate` | `hvac_modes`, `hvac_mode` | supported | `hvac_modes`. |
| `climate` | `native_temperature_unit` | supported | `unit`. |
| `climate` | `temperature_unit`, `current_temperature`, `target_temperature`, `target_temperature_low`, `target_temperature_high` | not a field | HA makes them from the native options, in the unit of the HA system. Older versions of HA have only these names. |
| `climate` | `min_temp`, `max_temp`, `target_temperature_step`, `precision` | supported | `min_temp`, `max_temp`, `target_temp_step`, `precision`. |
| `climate` | `native_target_temperature`, `native_target_temperature_low`, `native_target_temperature_high` | supported | `target` chooses them. |
| `climate` | `target_humidity`, `min_humidity`, `max_humidity`, `target_humidity_step` | supported | The same names. |
| `climate` | `preset_modes`, `fan_modes`, `swing_modes`, `swing_horizontal_modes` | supported | The same names. |
| `climate` | `preset_mode`, `fan_mode`, `swing_mode`, `swing_horizontal_mode` | supported | The same names in the value. |
| `climate` | `native_current_temperature`, `current_humidity`, `hvac_action` | supported | The agent reports them in the value. |
| `fan` | `speed_count`, `percentage` | supported | `speed_count`. |
| `fan` | `preset_modes`, `preset_mode` | supported | `preset_modes`. |
| `fan` | `oscillating`, `current_direction` | supported | `oscillate`, `direction`. |
| `light` | `is_on`, `brightness` | supported | `on` and `brightness` of the value. |
| `light` | `supported_color_modes`, `color_mode` | supported | `color_modes` in the spec, `color_mode` in the value. |
| `light` | `color_temp_kelvin`, `hs_color`, `xy_color`, `rgb_color`, `rgbw_color`, `rgbww_color` | supported | The same names in the value. |
| `light` | `min_color_temp_kelvin`, `max_color_temp_kelvin` | supported | The same names. |
| `light` | `effect_list`, `effect` | supported | `effects` in the spec, `effect` in the value. |
| `light` | the features `TRANSITION` and `FLASH` | supported | `transition` and `flash`. The agent gets them with the change. They are no part of the value. |
| `light` | `brightness_pct`, `brightness_step`, `brightness_step_pct`, `color_name`, `profile`, `white` of an action | not a field | HA changes them into the brightness and a colour of the light. `white` becomes `color_mode` `white` with a brightness. |
| `todo` | `todo_items` | supported | The value. |
| `todo` | the features of a list | supported | `features`. |

### Facts of HA for a light

HA Core 2026.10.4, 2026.11.1 and 2026.12.3 do this:

- **Transition.** `light.turn_on` takes a transition of 0 to 6553 seconds. HA makes a
  longer one 6553. hagent has the same limit, so a slow sunrise works.
- **Range of the colour temperature.** HA uses `min_color_temp_kelvin` and
  `max_color_temp_kelvin` for two color modes. For `color_temp` they are the limits of
  the control. For `rgbww` HA uses them to change a colour into cold and warm white. So
  hagent permits both fields with either color mode.
- **Kelvin out of the range.** HA sends the colour temperature of an action as it is,
  also when it is out of the range of the light. Only 2026.12.3 limits a colour that it
  changes into a colour temperature. For a light with `rgbww` and no `color_temp`, HA
  changes the colour temperature into cold and warm white. 2026.10.4 then gives a
  negative number for one of them. A group of two lights sends one value to both. So
  the integration sets the value to the nearest limit, as a lamp does. The app refuses a
  value out of the range.
- **Kelvin with no brightness.** 2026.10.4 fails with a `TypeError` when an action gives
  only a colour temperature to a light with `rgbww`, no `color_temp` and no known
  brightness. The agent gets no change. 2026.11.1 and 2026.12.3 use the brightness 255.
  The agent prevents the error when it writes a brightness after it makes the light.
- **Scenes.** A scene leaves out an attribute with no value. So the integration shows
  no effect as `off` when `effects` has `off`, and the scene can end an effect. A light
  that was on with a color mode and no known colour gets no command from the scene. So the
  agent writes a brightness and a colour after it makes the light.

## Options of a device

| HA option | hagent | Field or reason |
|---|---|---|
| `name`, `suggested_area` | supported | `name`, `suggested_area`. |
| `manufacturer`, `model`, `model_id` | supported | The same names. |
| `sw_version`, `hw_version`, `serial_number` | supported | The same names. |
| `configuration_url` | supported | `configuration_url`: only `http` and `https`, with no user name. |
| `identifiers`, `via_device`, `via_device_id` | not a field | hagent makes them, so that a device stays below its agent. |
| `default_name`, `default_model`, `default_manufacturer` | not a field | HA uses them for a device that has no name, model or maker of its own. An agent gives the real ones. |
| `connections` | left out | An address would join the device to a device of another integration. |
| `entry_type` | left out | It marks a device that is a service. An agent device is a normal device. |
| `translation_key`, `translation_placeholders` | left out | An agent has no translation files. |
