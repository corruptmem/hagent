---
id: TASK-210.31
title: 'Machine channel: limit the memory of each JSON body'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 12:43'
updated_date: '2026-12-11 00:13'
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
- [x] #1 Each JSON body and each WebSocket command of the channel has a limit for its values and its depth before the parse (test with a hostile body for each path)
- [x] #2 The unparsed bodies of one agent have a limit in bytes, and a test proves it
- [x] #3 A refusal has the error shape of its path
- [x] #4 The parsed bodies of the open model calls of one agent have a limit in memory, and a test with 16 open calls proves it
- [x] #5 JSON from the MCP port of the machine (endpoint.py, sse.py) has the same value and depth limit (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Measure each hostile shape on the unchanged code (probe process with a cap of 1.5 GB).
2. Add machine/bodies.py: one helper for all channel paths. Each agent has one byte count for its held bodies (128 MiB). The helper reads a body in parts, counts the values and the depth before the parse, parses one body of an agent at a time in a worker thread, and counts the parsed body until the request ends. One typed refusal; each path maps it to its own error shape.
3. Use the helper in ha_routes (REST and WebSocket), message_routes, request_routes, version_routes, ui_routes and the model paths. Control paths get lower limits (4 MiB, 100,000 values). /llm/ keeps 32 MiB and 1,000,000 values.
4. /llm/: take the model slot before the read. Split the relay into prepare and send: dump once in a worker thread, drop the parsed body, hold only the provider bytes while the provider works.
5. Limit the HA WebSocket connections of one agent. Keep messages as bytes.
6. MCP port: limit the values of each answer and each SSE event, and the open calls of one agent.
7. Split the long string scan of count_values into parts.
8. Tests for each path, the byte limit, 16 open model calls and normal large model traffic. Measure again. Update design-machine 6 and 18.6, api.md if necessary, and the CHANGELOG fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch machine-json-limits. The task stays In Progress for the review and the merge.

- machine/bodies.py reads the JSON body of each channel path except /otel/. It counts the values and the depth before the parse.
- Each agent has two counts of held bytes: 256 MiB for model calls and 128 MiB for all other requests. One request alone always fits.
- Paths other than /llm/ and /otel/: 4 MiB, 100,000 values, 100 levels. /llm/ keeps 32 MiB and 1,000,000 values.
- A model call takes its slot before the read. The relay has prepare and send in place of forward. An open call holds only the provider bytes.
- HA WebSocket: 32 connections for each agent, 4 MiB for one message.
- MCP port: 8 open requests for each agent, 100,000 values, 10,000 SSE events. Fixed: the app read only the first part of a large answer.
- A refused compressed body closes the connection. Before, aiohttp unpacked the rest.
- Evidence: AC 1 and AC 3 test_each_path_refuses_a_hostile_body_before_the_parse and test_each_websocket_command_has_the_limits. AC 2 test_the_unparsed_bodies_of_one_agent_have_a_limit. AC 4 test_16_open_model_calls_hold_no_parsed_body. All in app/tests/test_machine_bodies.py.
- Measured values: design-machine section 18.6.

Fix round after the review (branch machine-json-limits, main merged):
- S1: each Content-Encoding header counts.
- S2 and N3: the app calculates the size after the dump from the text and counts it before the dump. Test: test_text_that_grows_counts_before_the_dump.
- S3: the lines of one SSE event go into one buffer.
- S4: HAClient.command refuses 4 MiB or more with HATooLargeError before the send. The executor and the channel answer too_large. Found in addition: a subscription that HA refused came back at each connect and closed the connection. The client now drops it.
- S5: one count for all agents (machine.held_mib, 512 MiB) and one large parse at a time. The trace bodies, the mcp answers and the open HA WebSockets count too. An agent can have 16 HA WebSockets (before: 32).
- N1, N2, N4: section 7.1, test_the_limits_of_an_open_channel, test_a_disconnect_gives_each_held_byte_back.
- The default agent sends a message, a result and an ack again after rate_limited.
- Evidence for AC 5: test_the_answers_of_the_mcp_port_have_the_limits.
- Measured values: design-machine section 18.6.

Second fix round after the second review (branch machine-json-limits, main merged):
- B1: the HA client drops only the subscription that HA refuses after a connect, and tells its owner. A subscribe that raises leaves nothing in the client. The wait after a failed setup starts at 1 s and doubles up to 30 s. The scheduler logs a refused type, records a denied event for the trigger (detail ha_refused) and continues. It tries again at each connect, and after 60 s when HA did not answer. The state cache and the registry stay not current until HA accepts the subscription. The channel sends success false for the ID. The trigger check and the channel refuse state_reported and a type that is not a text.
- S1: an upload ends after 30 s with no new part. The sum of all counts of one agent is at most half of machine.held_mib. The worst model call counts with 208 MiB, so half of 512 MiB is enough. With a smaller value, the call passes when the agent has no other large request open.
- S2: the default of machine.held_mib is a sixth of the host memory above 1 GiB, from 128 to 512 MiB. A lower cgroup limit counts. The smallest supported host has 2 GiB (calculated, not measured).
- N1: test_the_limits_of_an_open_channel checks the 16 WebSocket connections. N2: section 18.6 and the fragment are correct now.
- Decision: a stop of up to 0.68 s for one string of 31 MiB is accepted (section 18.6).

Correction (lead, 2026-12-10): the stop of up to 0.68 s for one string of 31 MiB is not accepted for good, because it delays the events of all agents. It is a known limit in section 18.6. TASK-210.35 will fix it.

2026-12-10 lead: read the diff of the HA client, the state cache, the registry and the scheduler, and merged the branch into main. The full check and the VM release are open.

2026-12-10: released on the VM (main 847a07c7). The full check passed. The app started with no error, and both agents answer.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each JSON body and WebSocket command of a machine has a limit for its size, values and depth before the parse, and each agent and the app have a limit of held bytes. Verified by the named tests in app/tests/test_machine_bodies.py (full check of main green) and by the VM release of 2026-12-10. The long stop for one large string went to TASK-210.35.
<!-- SECTION:FINAL_SUMMARY:END -->
