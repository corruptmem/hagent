---
id: TASK-137
title: Agent-defined devices for managed outputs
status: To Do
assignee: []
created_date: '2026-12-02 23:39'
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
