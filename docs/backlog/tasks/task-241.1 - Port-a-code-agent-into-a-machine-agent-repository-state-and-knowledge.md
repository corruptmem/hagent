---
id: TASK-241.1
title: >-
  Code-agent runner for machine agents: run a code-agent repository in a machine
  without changes
status: Done
assignee:
  - '@builder'
created_date: '2026-12-12 00:01'
updated_date: '2026-12-25 21:07'
labels:
  - machine
dependencies: []
parent_task_id: TASK-241
ordinal: 346000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A code-agent repository is a git repository with a handle() entry function, the hagent client library (client/), agent.toml triggers, and state/. A machine agent runs its own loop and reaches HA only through the machine channel. The runner runs such a repository in a machine without changes, so that a later sync is a pull of the repository. This task adds a generic runner for this, and a procedure for the move.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The procedure is in the standalone README or design-machine.md
- [x] #2 The runner gives the hagent client library over the machine channel: HA reads and service calls through /ha/api, outputs through /outputs; the same scope checks apply
- [x] #3 The runner calls handle() with the typed Invocation values, from machine triggers made from the agent.toml schedules and subscriptions
- [x] #4 A testing switch turns each HA service call into an output value and sends nothing to HA; a test proves that no call reaches HA
- [x] #5 Two code-agent repositories can run side by side in one machine, each with its own handle(), state and tests
- [x] #6 The scope, inputs, outputs and triggers of a repository (agent.toml) map to the machine definition and its triggers; the procedure lists each field that has no machine equivalent
- [x] #7 A library call with no machine equivalent (for example llm.* or peer.*) fails with a clear error code, and a test covers it
- [x] #8 A test port of a sample code-agent repository runs on the VM and publishes its outputs
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Put the runner in machine-agent/src/hagent_runner (stdlib only, Python 3.13 syntax). The image tar ships it beside hagent_agent. The client library needs Python 3.14 (hagent.types fails to import on 3.13), so each repository runs in a child process with its own Python 3.14 venv. The image also ships the client source.
2. Supervisor (python3 -m hagent_runner): reads /etc/hagent-runner/runner.toml and starts one child for each repository. One child per repository, because two repositories can both have the module agent.
3. Child: reads agent.toml (triggers, old schedules and subscriptions, outputs, devices). It declares the outputs under the output prefix. It runs time triggers with local timers (5-field cron in the HA time zone, every_seconds, at) and event triggers with subscribe_events on /ha/api/websocket, with debounce. It builds the invocation data of the code harness and calls handle().
4. Transport: a _hagent_channel module maps each library tool to the channel (ha.get_state, get_history, find_entities, call_service through /ha/api; output.set through /outputs; self.pin through /messages and /pins). Each other tool fails with no_machine_equivalent.
5. Testing switch: a non-read service call becomes a value of the output <prefix>service_calls; nothing goes to HA.
6. Inbox: at most one repository owns the inbox: invocation -> call, peer -> peer, trigger -> schedule or event. Operator messages get a short reply.
7. Tests in machine-agent/tests (transport, cron, toml, switch, codes) and app/tests (end to end with the client library on 3.14, two repositories).
8. Procedure in docs/design-machine.md; changes fragment; report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built the runner (branch runner).
- Place: machine-agent/src/hagent_runner. The image tar ships it beside hagent_agent. The image also ships the client source in /usr/local/lib/hagent-agent/client and the unit hagent-runner.service (not enabled). The client library does not import on Python 3.13 (NameError in hagent.types), so each repository runs in a child process with a Python 3.14 venv. The supervisor uses only the standard library on the Python of the image.
- Transport: a _hagent_channel module. ha.get_state, ha.get_history, ha.find_entities and ha.call_service go through /ha/api (service calls on the HA WebSocket, else REST). output.set goes through /outputs with the output prefix. self.pin, self.unpin and self.list_pins go through /messages and /pins. Each other call fails with no_machine_equivalent.
- Triggers: no channel or operator route makes app triggers for a machine. So the child runs the agent.toml triggers itself: local timers (cron in the HA time zone with the rules of the app), and subscribe_events on the HA WebSocket with debounce and own-write marks from the HA context.
- Inbox: at most one repository (inbox = true). invocation becomes call, trigger becomes schedule or event, peer becomes peer. An operator message gets a short reply.
- Testing switch: testing = true writes each non-read service call as a value of <prefix>service_calls and as a JSON line, and sends nothing to HA.
- Tests: machine-agent/tests/test_runner.py (40) and app/tests/test_machine_runner.py (two repositories as child processes with the real client library).
- Procedure and field mapping: docs/design-machine.md section 20.
- Not done: the test port on the VM (criterion #3, for the lead). The report holds the steps.

Review fixes:
- The channel can end a subscription and keep the socket open. The child now closes the socket and subscribes again.
- own is decided at the end of the debounce: HA sends the state change before the result of the call.
- One lock covers the connect of the HA WebSocket.
- A refused record value of the testing switch goes to the log, not to handle().
- The cron day-of-week a/n ends on Saturday, as in the app.
- The supervisor keeps the default agent off with a drop-in when a repository has inbox = true.
- The tests bind their sockets in a short /tmp folder.
- Section 20 requires the level read while testing = true. A return_response read still goes to the channel.
- Procedure step 6 runs the tests of each repository in its venv.

Review fixes (review-241.1):
- Testing mode records each service call, also one with return_response. A testing repository starts only at the HA level read (GET /self/scope).
- A failed subscribe closes the HA WebSocket, so the child subscribes again with its back-off.
- Old agent.toml: a subscription with the ID of a schedule gets <id>_event, as in the app.
- A repository with event triggers needs debounce_seconds of at least 1 s. A service call on REST logs a warning.
- data.text holds text, as in the router.
- Pins and attention texts get the mark [<repo name>]. list_pins and unpin see only the pins of the repository. self.pin now gives the pin ID, not the message ID.
- Section 20 names the differences in origin, trigger.debounce_seconds, the autumn cron hour, data.peer and the lease redelivery.

VM test port 2026-12-12 (criterion #3), on the standalone VM after the update to main (TASK-241.3 and TASK-241.4 merged):
- Test machine agent at the level read, scope sun.sun, no egress. A standalone Python 3.14 and the pydantic wheels went into the machine offline (the image has Python 3.13).
- --check passed. One run (--once tick) read sun.sun, published sample_reading, and wrote the service call switch.turn_on switch.none only to sample_service_calls. The app log has no service call.
- hagent-runner.service ran 2 scheduled runs in 140 s with no error, after one fix: the service starts in /, python -m puts the start folder on the path, and /hagent (the metadata folder) imported as an empty namespace package. Commit 4648425f fixes it, with a test.
- The sample of the build report had no output name. The app and the runner both require name; real repositories give it.
- Runner service disabled again after the test.

2026-12-25 backlog review at 6339f742. Criterion 1: design-machine.md section 20.8. Criteria 2 to 5 and 7: test_runner.py and test_machine_runner.py. Criterion 6: section 20.9 lists the fields. Criterion 8: the VM test of 2026-12-12 in these notes. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The runner runs code-agent repositories in a machine with no change of their code. The runner tests and the recorded VM test prove the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
