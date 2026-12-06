---
id: TASK-179
title: 'HA integration: write only the changed output entities on an agent message'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-06 17:12'
updated_date: '2026-12-06 18:26'
labels: []
dependencies: []
type: bug
ordinal: 222000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
HA logs 'Updating state for sensor... (HagentOutputSensor) took 1.4 seconds'. Each agent message (on_message and hello in runtime.py) sends one dispatcher signal to all hagent entities, about 385. Each entity then writes its state, and each write reads about 10 properties. Each property calls find_output, which scans all outputs and copies a dict, and managed_devices, which copies every device. The work is O(entities x outputs) per message and creates much garbage on a host that is short of memory.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An update for one agent writes only the entities of that agent (per-agent signal or an equivalent filter)
- [x] #2 An entity whose state and attributes did not change does not write its state
- [x] #3 Output lookup uses an index that the runtime builds once per snapshot, not a scan per property read
- [x] #4 Device and name lookups do not copy all devices per call
- [x] #5 Tests (pytest-homeassistant-custom-component) prove: a message for agent A does not write entities of agent B; an unchanged output does not write; changed outputs still update; availability changes still update all affected entities
- [x] #6 mypy against HA 2026.11 and both integration test suites pass
- [x] #7 Changelog fragment changes/TASK-<id>.md
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. const.py: add signal_agent(entry_id, agent_id), a dispatcher signal for one agent. signal_agents stays for the platforms that add new entities.
2. runtime.py: add AgentIndex (outputs, inputs and managed devices by key, no copies). The runtime builds it once per snapshot and caches it by snapshot identity. managed_device_name, _output_names, _sync_devices, _move_outputs and _clean_output_ids use it. output_device takes the device index.
3. runtime.py: on_message (agent, agent_removed) sends signal_agent for that agent only; on_hello sends it for each agent.
4. entity.py: entities subscribe to signal_agent of their agent. Each entity class gives a source: the snapshot data that its state reads (agent fields, the output and its device, the input spec) plus availability. The entity writes only when the source changed. A link change always writes.
5. Entities read outputs, inputs and devices through the index.
6. Tests: count state writes per message (agent A vs agent B, unchanged output, changed output, link down/up). Run integration tests (2026.10 and 2026.11), ruff and integration mypy.
7. Changelog fragment changes/TASK-179.md and report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented: per-agent signal signal_agent, AgentIndex per snapshot (runtime.index), and a source check per entity (agent entities: rendered state and attributes; outputs: output, name, availability; inputs: spec, availability). Link changes write every entity. tests/test_writes.py counts state_changed and state_reported events: before, one message for one of two agents (10 entities each) wrote 20 entities; after, a changed output writes 1, a status change writes 1, an unchanged snapshot writes 0. Both integration suites and the integration mypy pass.

Round 2 (review S1, N2, N4): the output and input entities store the value_at of the current snapshot when HA adds them, so a later write without a new value (outputs withheld, a new name) carries no old context. New tests: withheld outputs carry no fixture context (fails without the fix), a new value_at for the same value fires state_reported with the new context, the hello after a reconnect writes a changed output. integration/tests 121 passed, tests_ha2611 21 passed, typecheck-integration no issues in 22 files, ruff passes.
<!-- SECTION:NOTES:END -->
