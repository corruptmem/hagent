---
id: TASK-137
title: Agent-defined devices for managed outputs
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 23:39'
updated_date: '2026-12-03 00:25'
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
- [x] #1 An agent can define, update and delete devices and assign outputs to them (self tools and agent.toml); limits and validation tested
- [x] #2 The integration creates the devices with via_device and suggested area, moves outputs between devices, and cleans up deleted devices; tests on both HA Core versions
- [x] #3 Link revision documented and compatible both ways; Outputs tab groups by device; docs and CHANGELOG fragment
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch task-137 (app, link, integration, UI, docs).

Choices:
- Delete of a device that outputs use: refused with device_in_use (the message names the outputs). No ungroup: a move changes the HA names of the entities, so the agent moves them on purpose.
- Bound: MAX_DEVICES = 50 per agent, a constant, not a core field. [devices] is outside [core], as [outputs] is, so wider_reach never sees it: guard.py is unchanged, and a new device is not a wider reach. The judge still sees each agent.toml diff.
- Suggested area: the integration matches an area ID first, then an area name, and applies it only when it creates the device. An unknown area is ignored: agent text never creates an HA area. A later change in HA wins.
- agent.toml apply order: delete stray devices that no output names; create and change declared devices; output deletes, changes, creates; delete the other stray devices. An output device must name a [devices] table of the same file (outputs.<key>.device).
- Link revision 6: snapshot field devices (sent only with outputs, left out with them, empty for shadow agents) and output field device. An older integration ignores both; with an older app (outputs without devices) the integration drops managed devices and puts outputs on the agent device. A snapshot without outputs changes no device.
- Integration: creates the agent device, then the managed devices (via_device_id), moves output entities with the entity registry, then removes devices that left the list. Stale-device removal, _forget and agent_for_device know the <agent>_device_<key> identifiers.
- The base prompt lists Managed devices only when the agent has some, so prompts of agents without devices do not change.

Changes to existing behaviour: the integration now removes devices with async_remove_device (HA 2026.11 deprecates remove_config_entry_id), and agent_for_device reads device.config_entry_id (HA 2026.11 deprecates config_entries).

Known edge: a swap of devices at exactly 50 can fail with limit_reached in the apply (creates come before the removal of stray devices that outputs still name); the next reload with fewer devices passes.

Tests: app tests touched (test_managed_devices, test_outputs, test_link, test_code_declarations, test_code_agent_toml, related tool, turn and scheduler tests) pass; integration tests/ (HA 2026.10.4) and tests_ha2611/ (HA 2026.11.1, bare HA with real registries) pass; mypy for app and integration pass; npm run check passes. The full mise run check was not run (lead runs it after merge).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Built by an hc builder, independent review (should-fix S1-S3 fixed by the lead), merged into impl2; full check passed. Released in 0.5.35; the integration part needs an HA restart.
<!-- SECTION:FINAL_SUMMARY:END -->
