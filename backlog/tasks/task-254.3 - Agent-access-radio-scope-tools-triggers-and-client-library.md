---
id: TASK-254.3
title: 'Agent access: radio scope, tools, triggers and client library'
status: To Do
assignee: []
created_date: '2026-12-18 15:33'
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
Agents read the radio store through a new `radio` tool group with its own scope in the definition. The tools list scanners, list devices (with filters on last seen, resolved identity, manufacturer, scanner and area), read one device in full, and read RSSI history per scanner (raw or per minute). Code agents get the same reads through a client library module. Triggers can fire on derived radio events: a new device, a device gone, a resolved identity seen or gone. A trigger never fires once per advert.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each radio tool passes the runtime scope check; a test proves that a call without the radio scope never reaches the store
- [ ] #2 Tool results stay under the tool result limit; long results are cut and say so (`truncated: true`)
- [ ] #3 The client library module gives code agents the same reads, and the generated tool modules include it
- [ ] #4 Event triggers support the derived radio events with debounce; a test proves that a burst of adverts gives one fire
- [ ] #5 docs/design.md section 8 and docs/api.md describe the scope, the tools and the triggers
<!-- AC:END -->
