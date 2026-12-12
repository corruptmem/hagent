---
id: TASK-210.28
title: 'Machine /permissions, /subscriptions and /outputs panels'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-12 00:07'
labels:
  - machine
  - frontend
  - security
dependencies:
  - TASK-210.6
  - TASK-210.39
parent_task_id: TASK-210
ordinal: 309000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build three panels. /permissions: HA entities with a Read or Control choice and a bin, allowed models, peer agents, and network hosts of the egress allowlist with a bin and 'Allow a host'. /subscriptions: what wakes the agent and what it listens to (HA subscriptions on the channel, triggers, schedules), each with its last time and a switch that pauses it. /outputs: the HA devices of the agent with their entities, and entities without a device, each with ID and state. Each change goes through the app and a new definition version, never through the agent. The design is the board 'Machine agent – /permissions, /subscriptions and /outputs panels' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A scope change in /permissions writes a new definition version and reaches the machine through /hagent; an out-of-scope call still never reaches HA (test)
- [x] #2 A host added or removed in /permissions changes the egress allowlist (test)
- [x] #3 A paused subscription stops its wakes and its HA events until the operator turns it on again (test)
- [x] #4 /outputs groups the outputs of the agent by device (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. /permissions: edits go through PUT api/agents/{id} (changeDefinition, base_version), so each saved change makes one definition version and passes the definition checks. A pure frontend module maps rows to the definition: at control, a Read row is in inputs.entities and a Control row in tools.ha.scope.entities (the meaning of grants.py). A Read to Control change at level read is a level rise: the other scope entities move to inputs first; a change that gives control of a domain or another target is refused. Admin, devices, areas, floors, labels, services and outputs stay as they are.
2. Models: read-only list of the allowed models of the machine type settings, with a link to Settings > Machine agents > Models. Keep the chat model chip.
3. Peers: edit send_to and accept_from (peer pickers). No A2A.
4. Network: egress list with bin and Allow a host; the app checks the form.
5. /subscriptions: new routes GET api/agents/{id}/machine/subscriptions (rows of the trigger table with last time and count) and PUT .../subscriptions/{item}/enabled (scheduler set_enabled).
6. /outputs: restyle by device as on the board.
7. Tests: Python (AC 1, 2, 3), vitest (row mapping invariants, panels, grouping AC 4). Fake API and seed. Docs, changes fragment, screenshots, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator decision 2026-12-11: the /permissions panel allows edits in the panel, as on the board (Read/Control switch, bin, add an entity or domain, Edit of peer agents, allow a host). This overrides the general preference of no edit forms for definitions, for this panel. Each edit writes a new definition version. The /subscriptions pause switch is part of the same decision.

Build of 2026-12-11 (commit 5ee18cd0, branch machine-perms):
- /permissions: each edit saves the full definition with PUT api/agents/{id} and the read version. One saved edit is one version. haAccess.ts maps the rows to the definition with the meaning of grants.py. It gives access only to the changed row and refuses more (AccessError). A rise from read to control moves the other scope entities and devices to inputs. It refuses the rise when the scope has a domain, area, floor, label or all. At admin the panel changes nothing.
- Models: no own list. The panel shows machine.allowed_models of the type settings with a link to Settings > Machine agents > Models. The chat model stays in the panel, because the composer chip opens /permissions.
- Peers: Edit of send_to and accept_from. send_to has no effect until TASK-210.6 adds /a2a.
- /subscriptions: new routes GET api/agents/{id}/machine/subscriptions and PUT .../subscriptions/{item_id}/enabled. The switch uses set_enabled of the scheduler: no job, no HA subscription. A row also shows the TASK-233 reason of a denied event. Nothing in the machine can create a trigger yet. The HA WebSocket subscriptions of the channel live only with their connection, so they have no row.
- /outputs: one card for each managed device, then the outputs with no device and the entities of the field outputs.
- Tests: test_machine_permissions.py (AC 1), test_machine_permissions_egress.py (AC 2), test_machine_subscriptions.py (AC 3), haAccess.test.ts (no-widening rule), machinePermissionPanels.test.tsx (panels, AC 4). The TASK-233 machine case moved from Triggers.test.tsx to machinePermissionPanels.test.tsx.
- Checks: touched and structure tests 67 passed, ruff, ruff format, strict mypy, npm run check (1040 tests). Screenshots: briefs/build-210.28-shots.

Fix round of 2026-12-11 (commits 20027ed0, a53f095f), after the review of 0018e890:
- B1: the panel never changes tools.ha.services. It refuses a change of the level while the list is not empty. A Control row shows the limit (Control: lock.lock only).
- B2: at the level none, the first new row clears inputs.entities and inputs.devices. The inputs give no Read at none, and the panel says so.
- I1: a peer save applies the added and removed IDs to the newest list. N2: an ID with no live agent shows as (deleted) and can go.
- I2: haAccess.ts computes each entity row from the agent_scope rules (outputs, inputs, covering targets from the HA catalogue). Rows show Control (output) or Control (via X) with no switch. A Read or a bin with no effect is refused. N4: Add of a name that the agent already has is refused with the source.
- N1: long output, device and peer names wrap.
- N3: haAccess.test.ts checks each change against an oracle table that follows agent_scope, not haRows. Mutations M7, M8, B1 and I2 fail tests.
- Main was already in the branch. Checks: 48 Python tests, npm run check (1046 tests). Report: briefs/fix-210.28-report.md.

Second fix round of 2026-12-11 (merge 383b3d15, fix 2c86c16a), after review 2:
- Merged main (13 commits). Two conflicts, both resolved by keeping both sides: machine/component.py (db_parts and the TASK-210.30 methods) and design-machine.md (18.14 and the new section 19).
- I1, N2: when the definition names a device, area, floor or label, the HA edits stay off while the catalogue loads, fails or is stale. The panel says why.
- I2: GET api/ha/catalog sends the labels of each area. registryOf adds the entities of a labelled area to the label.
- N1: a refusal because of an output names the field outputs of the definition.
- Checks: 65 Python tests, ruff, ruff format, strict mypy, npm run check (1055 tests). Report: briefs/fix2-210.28-report.md.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Machine /permissions, /subscriptions and /outputs panels. /permissions edits HA access per row (Read/Control, bin, add), peer agents and egress hosts; each edit is one definition version. The panel computes each row's real access with the rules of agent_scope (outputs, covering targets, area labels) and refuses any click that would change another row or drop the services list; edits wait for a current HA catalogue. Two security review rounds (fuzz of 5,400 clicks: no widening). /subscriptions lists triggers with a pause switch (no wakes, no HA events while paused). /outputs groups by device. Full check green at 9e0e1f01 (7559 app, 1055 frontend). Live on the VM 2026-12-12: Control on sun.sun refused with the reason (Domain weather), no version; bin on sensor.sun_next_noon made version 79 without it; test agent restored (version 80). Peer 'Can message' has no effect until TASK-210.6.
<!-- SECTION:FINAL_SUMMARY:END -->
