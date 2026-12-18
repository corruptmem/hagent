---
id: TASK-254.3
title: 'Agent access: radio scope, tools, triggers and client library'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-18 15:33'
updated_date: '2026-12-18 23:00'
labels:
  - radio
  - app
dependencies:
  - TASK-254.2
parent_task_id: TASK-254
ordinal: 376000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Machine agents read the radio store through new machine channel routes, with a `radio` scope of their own in the definition. The routes list scanners, list devices (with filters on last seen, resolved identity, manufacturer, scanner and area), read one device in full, and read RSSI history per scanner (raw or per minute). A code-agent repository that runs in a machine (TASK-241.1 runner) gets the same reads through a client library module over the channel. Triggers can fire on derived radio events: a new device, a device gone, a resolved identity seen or gone. A trigger never fires once per advert.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each radio route passes the runtime scope check; a test proves that a call without the radio scope never reaches the store
- [ ] #2 Results stay under the channel response limit; long results are cut and say so (`truncated: true`)
- [ ] #3 The client library module gives a repository in a machine the same reads through the runner
- [ ] #4 Event triggers support the derived radio events with debounce; a test proves that a burst of adverts gives one fire
- [ ] #5 docs/design-machine.md and docs/api.md describe the scope, the routes and the triggers
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Definition: add the group radio to TOOL_GROUPS (default off). The machine path reads tools.radio (MACHINE_SHOWN_FIELDS).
2. Tools: tools/radio_tools.py with radio.list_scanners, radio.list_devices, radio.get_device, radio.get_history. authorize checks the group and the arguments before any store access. Results are cut under the limit with truncated: true. Raw history has a range cap.
3. Machine channel: GET /radio/scanners, /radio/devices, /radio/devices/<address>, /radio/history. Each route runs the same authorize-then-run path with the origin machine.
4. Runner: Transport maps radio.* to the channel routes. Regenerate the client library (hagent.radio and _models).
5. Triggers: an event trigger with radio_events (kinds) and the filters identity and address. The scheduler subscribes to RadioStore.subscribe_events and uses the existing debounce path. Runner agent.toml radio triggers need a channel feed (TASK-254.4): open point.
6. UI: a radio row in the machine permissions panel. Docs: design-machine section 5, section 5.9, section 20.3; design section 8 and 12; api.md; changes/TASK-254.3.md.
7. Tests: a scope test for each tool and each route with a store double that raises; a burst test with one delivery; runner transport test.
<!-- SECTION:PLAN:END -->
