---
id: TASK-254.3
title: 'Agent access: radio scope, tools, triggers and client library'
status: To Do
assignee: []
created_date: '2026-12-18 15:33'
updated_date: '2026-12-18 22:35'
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
