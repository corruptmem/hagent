---
id: TASK-210.31
title: 'Machine channel: limit the memory of each JSON body'
status: To Do
assignee: []
created_date: '2026-12-10 12:43'
labels:
  - machine
  - security
dependencies: []
parent_task_id: TASK-210
priority: high
ordinal: 320000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A machine agent can send a JSON body of 32 MiB to each channel path. json.loads makes one object for each value, so 32 MiB of empty lists needs more than 1 GB and stops the event loop. TASK-210.18 added json_text.loads_bounded and uses it for /otel/ and /llm/. These places still parse without a limit: ha_routes.py (service calls and the WebSocket commands), message_routes.py, request_routes.py, version_routes.py and ui_routes.py. Also, the channel reads a body before it checks the model slots, and one agent can have 256 open requests, so the unparsed bodies of one agent can hold 8 GB.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each JSON body and each WebSocket command of the channel has a limit for its values and its depth before the parse (test with a hostile body for each path)
- [ ] #2 The unparsed bodies of one agent have a limit in bytes, and a test proves it
- [ ] #3 A refusal has the error shape of its path
<!-- AC:END -->
