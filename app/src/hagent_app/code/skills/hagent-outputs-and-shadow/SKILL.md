---
name: hagent-outputs-and-shadow
description: Managed outputs, required outputs and staleness, shadow mode (what runs, what is recorded) and the change from shadow to live mode in hagent. Load it when you declare or write an output, when an error wake reason from the source stale_outputs arrives, or when you plan to go live.
---

# Outputs, shadow mode and going live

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
- `[core]` limits the outputs: `guardrails.max_outputs`, and the allowlists
  `guardrails.output_keys` and `guardrails.output_platforms`.
- The key and the platform of an output stay fixed. A new key is a new
  entity.

## Devices

By default each output is on your agent device in HA. To group outputs,
declare a **device** and name it in each output:

```toml
[devices.bedroom]
name = "Bedroom Climate"
suggested_area = "bedroom"  # optional: an HA area ID or name
model = "Room readings"     # optional

[outputs.bedroom_temp]
platform = "sensor"
name = "Temperature"
device = "bedroom"
```

- HA shows the output as "Bedroom Climate Temperature", on a device below
  your agent device.
- HA sets the area only when it creates the device. An area that HA does
  not have is ignored. The operator can change the area in HA later.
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

## Shadow mode

`mode = "shadow"` in `[core]` makes the agent run in shadow mode:

- **Recorded, not sent:** each HA write, each output value and each peer
  message. Each recorded write is a **would-be write**. HA sees nothing.
- **Run for real:** reads of HA, model calls (under the budget), writes
  to your own repository.
- **Shadow overlay:** your reads of HA show your own would-be writes for
  24 hours, so code that steps from the current value works.
- A call that needs approval fails with `approval_required`.

Shadow mode is your test environment. Run new code there, read the
would-be writes in the logs (`logs__read`), and improve the code. Be
decisive: in shadow mode, the HA writes and the output values of the
agent do not reach HA.

## Going live

Live mode is `mode = "live"` in `[core]` (or no mode key). The judge
rejects this change unless the operator instructions ask for it: it widens
the reach of the agent. So:

- When the operator instructions say when to go live (for example "go
  live after a week of good shadow results"), meet the condition, show the
  evidence in `knowledge/`, and change the mode.
- Else ask the operator once with `operator__ask`. Give the evidence: the
  period, the would-be writes, the comparison with the expected
  behaviour. Go on with other work while you wait.

A change from live to shadow removes the output entities from HA. A
change back makes new entities: their HA customisations are gone.
