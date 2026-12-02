---
id: TASK-137
title: Agent-defined devices for managed outputs
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-02 23:39'
updated_date: '2026-12-02 23:45'
labels: []
dependencies: []
priority: medium
type: feature
ordinal: 180000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request 2026-12-02. Today the integration puts every managed output of an agent under the one agent device (identifiers (hagent, agent_id)), next to the agent's own status entities. Add: (1) a new managed object kind 'device' that an agent defines with its self tools and, for code agents, in agent.toml (next to outputs): key (same rules as output keys), name (1-64 chars, no Cc/Cf), optional suggested area (an HA area ID or name; applied when HA creates the device only, so later operator changes in HA win), optional model text. (2) An optional output spec field 'device' = the key of one of the agent's devices; outputs without it stay on the agent device. (3) The integration creates each agent device in HA as its own device (identifiers (hagent, '<agent_id>_device_<key>'), via_device = the agent device, manufacturer as today), puts the outputs on it (has_entity_name stays, so HA shows '<device name> <output name>'), moves an output when its device field changes, and removes an HA device that the agent deleted (refuse delete of a device that outputs still use, or ungroup them: choose and document). (4) Limits: a runaway bound on devices per agent, far above legitimate use. (5) The Outputs tab of the UI groups outputs by device (status view, no long text). (6) Link protocol: a new revision; an older integration ignores the field (outputs stay on the agent device); an older app sends none. Example use: the Climate Fusion agent makes a 'Bedroom Climate Fusion' device in the Bedroom area with all the bedroom readings.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent can define, update and delete devices and assign outputs to them (self tools and agent.toml); limits and validation tested
- [ ] #2 The integration creates the devices with via_device and suggested area, moves outputs between devices, and cleans up deleted devices; tests on both HA Core versions
- [ ] #3 Link revision documented and compatible both ways; Outputs tab groups by device; docs and CHANGELOG fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. App model: DeviceSpec (key, name, suggested_area, model) and the optional output field device. Runaway bound MAX_DEVICES = 50 per agent, a constant (not a core field).
2. Storage: new table managed_devices (timestamp migration). Deleted with the agent.
3. OutputsComponent holds the kind device: list, create, update, delete. Delete of a device that outputs use fails with device_in_use (no ungroup: an ungroup would move and rename HA entities unasked). An output create or update with an unknown device fails with unknown_device, inside the transaction.
4. Self tools: kind device in StateKind, Kind, SPEC_CHECKS, the declared kinds, the prompt state and the update entries. Scheduler routes the kind to the outputs component.
5. agent.toml: [devices.<key>] tables; outputs.<key>.device must name a declared device. Apply order: delete unused stray devices, create and update devices, output deletes, changes and creates, then delete the other stray devices.
6. Guard: [devices] is outside [core], as [outputs] is. A new device is not a wider reach. No guard change.
7. Link revision 6: snapshot field devices (sent with outputs, left out with them), output field device. Shadow agents send an empty list.
8. Integration: create agent device, then sub-devices (identifiers <agent>_device_<key>, via_device_id = agent device). Suggested area: area ID first, then name; only for a new device; an unknown area is ignored (agent text never creates an HA area). Move output entities with the entity registry, then remove sub-devices that left the list. Fix stale-device removal, _forget and agent_for_device for sub-devices. A snapshot without devices changes no device.
9. UI: the Outputs tab groups outputs by device.
10. Docs (api.md, link.md, link-messages.json, skill, design-code-first), changes/TASK-137.md, tests on both HA Core versions.
<!-- SECTION:PLAN:END -->
