---
name: hagent-outputs
description: Managed outputs, their devices, required outputs and staleness in hagent. Load it when you declare or write an output, or when an error wake reason from the source stale_outputs arrives.
---

# Outputs

## Outputs

An **output** is an HA entity that your agent owns, for example a sensor
with a target temperature. Declare it in `agent.toml`:

```toml
[outputs.flow_target]
platform = "sensor"
name = "Flow target"
unit = "°C"
device_class = "temperature"
```

- The code sets values with `hagent.output.set(values={"flow_target": 41.5})`,
  or returns them in the result.
- `[core]` limits the outputs: `guardrails.max_outputs`, the allowlists
  `guardrails.output_keys` and `guardrails.output_platforms`, and
  `guardrails.max_output_changes` (changed values in 60 s, default 120).
- The key and the platform of an output stay fixed. A new key is a new
  entity.

## Devices

By default each output is on your agent device in HA. To group outputs,
declare a **device** and name it in each output:

```toml
[devices.bedroom]
name = "Climate"
suggested_area = "bedroom"  # optional: an HA area ID or name
model = "Room readings"     # optional

[outputs.bedroom_temp]
platform = "sensor"
name = "Temperature"
device = "bedroom"
```

- HA shows the output as "Climate Temperature", on a device below your
  agent device, in the area Bedroom. The entity ID is
  `sensor.bedroom_climate_temperature`.
- Names: HA puts the area, the device name and the output name together.
  Do not put the room in the device name: `suggested_area` gives it. Do
  not put the room or the device name in the output name. hagent removes
  a leading area name or device name from a name, but a clean name in
  `agent.toml` is clearer.
- HA sets the area only when it creates the device. An area that HA does
  not have is ignored. The operator can change the area in HA later.
- Use a `suggested_area` that HA has. When you are not sure that HA has
  the area, keep the room in the device name.
- Do not rename an existing device or output only to clean its name:
  hagent cleans it.
- A change of `device` moves the entity in HA. A device that you remove
  from the file goes after its outputs moved.
- You can have at most 50 devices.

## Required outputs

Each output is **required** unless its table has `required = false`. A
required output must get a write or a confirmation (the same value sent
again) within its **staleness duration**: its own `stale_after_seconds`,
else the one of the `[freshness]` table (default 300 seconds). A stale
required output wakes a turn with an `error` reason from the source
`stale_outputs:<keys>`. Then find why
the code did not write it, and fix the code. Mark an output
`required = false` only when the code writes it on events, not on a
schedule.
