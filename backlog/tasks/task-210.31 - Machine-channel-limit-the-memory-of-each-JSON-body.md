---
id: TASK-210.31
title: 'Machine channel: limit the memory of each JSON body'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 12:43'
updated_date: '2026-12-10 14:10'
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

The re-review of TASK-210.18 found four more cases:

- Parsed bodies add up. Each model call on /llm/ holds its parsed body until the provider answers, and one agent has 16 model slots. Measured with a body of 4.3 MiB (about 990,000 values): 1 call raised the memory by 131 MiB, and 4 calls raised it by 471 MiB. A linear fit gives about 2 GB for 16 calls.
- The relay writes the body on the event loop. `forward` in providers/relay.py calls json_text.dumps there. Measured stop of the event loop: 0.36 s for 1 call, 0.80 s for 4 calls and 2.86 s for 8 calls.
- One long string on /llm/ can stop the app. The parse of one string of 32 MiB holds the interpreter lock for 0.4 s (measured), also from a worker thread.
- JSON from the MCP port of the machine has no limit for its values. machine/endpoint.py reads up to 8 MiB and machine/sse.py reads up to 4 MiB with json.loads. The agent controls both texts. Nobody measured this case.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each JSON body and each WebSocket command of the channel has a limit for its values and its depth before the parse (test with a hostile body for each path)
- [ ] #2 The unparsed bodies of one agent have a limit in bytes, and a test proves it
- [ ] #3 A refusal has the error shape of its path
- [ ] #4 The parsed bodies of the open model calls of one agent have a limit in memory, and a test with 16 open calls proves it
- [ ] #5 JSON from the MCP port of the machine (endpoint.py, sse.py) has the same value and depth limit (test)
<!-- AC:END -->
