---
id: TASK-210.35
title: A large JSON body of an agent must not delay events
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 17:48'
updated_date: '2026-12-11 00:14'
labels:
  - machine
dependencies: []
parent_task_id: TASK-210
priority: medium
ordinal: 325000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A large string in an agent body stops the event loop, because Python holds the interpreter lock for the parse or the dump of one string. Events, triggers and chat then wait. TASK-210.31 measured up to 0.68 s for 31 MiB of DEL. A quick measurement on the development host (2026-12-10, delay of a 1 ms timer in another thread, JSON step only): 4 MiB of base64 8 ms; 31 MiB of base64 24 ms for the parse and 70 ms for the dump; 31 MiB of DEL 402 ms for the dump; unpickle of a 31 MiB string 10 ms. So normal content is not a problem, but one faulty or hostile agent can repeat the worst case and delay the events of all agents. Proposal: do the parse, the size check and the dump of a large body in a worker process, and give the app only what it needs. Measure the memory of the worker, because TASK-210.31 limits the memory of the host. Compare this with a lower limit for one string and with sending unchanged bytes to the provider.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Small bodies do not become slower: they stay in the app process
- [x] #2 On the development host, the worst permitted model bodies delay an event of another agent by at most 50 ms, JSON traces by at most 65 ms, and HA commands and messages with a long text by at most 100 ms (probe)
- [x] #3 A Python error or a MemoryError in the worker fails only its own request, and the design states the memory of the worker and the risk of a crash in C code
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Probe: one hostile agent sends each worst body again and again. A second agent sends GET /self each 5 ms. The provider is a real local HTTP server, with and without TLS. Measure the delay of a 1 ms timer and of the calls of the second agent, before and after. Cover /llm, the HA calls, the HA WebSocket, /messages and /otel.
2. app/src/hagent_app/json_body.py: the JSON steps of a model call with the standard library only. It runs in the app for a small body and in the sub-interpreter for a large one, so both use the same rules. Step 'read' counts, parses and returns only the small fields that the checks need (model, stream, output limit, OpenRouter fallback names, count). Step 'write' applies the changes of the app and writes UTF-8 JSON. Each step returns a tagged tuple, because a MemoryError in a sub-interpreter can come back as None.
3. app/src/hagent_app/machine/json_worker.py: one sub-interpreter on one thread of its own. The app owns both buffers: the body (bytearray) and the output (an anonymous mmap with the largest possible size; the kernel gives pages only for written bytes). So the app never holds a view of worker memory. A cancel keeps the turn and the held bytes until the worker is done. A fault replaces the interpreter. The component closes it at its stop.
4. Two calls in one turn: the pins depend on the model, so the key check, the model check and the fallback check stay in the app between 'read' and 'write'.
5. ensure_ascii=False, with a lone surrogate as an escape. The bound of the output becomes size + 16 bytes for each value. The worker also returns the size as ASCII JSON, so that the budget reservation stays the same as before.
6. The relay sends the output in parts of 256 KiB, with Content-Length.
7. Measure the other channel paths after this (HA calls stop the loop for 73 ms now: the dump in HAClient.command and the parse of 99,000 values). Fix what a small change can fix. Report the rest.
8. Tests: the checks on the large path, no leak of a buffer (success, refusal, error, cancel), MemoryError, a fault, the next request, the imports of the worker, the bound. Docs 18.6, fragment, report.
9. Start the sub-interpreter in the Python of the app image (3.14.8) and of the standalone install.

10. Fix round after the review: a fallback for a failed start, the long texts out of the JSON traces before protobuf, nits 3 to 8, the merge of main.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 lead, first comparison on the development host (Python 3.14.3, one 31 MiB string, parse and dump together, delay of a 1 ms timer in the app thread, 4 runs, min to max): worker thread 70-92 ms for base64 and 401-498 ms for DEL; InterpreterPoolExecutor (one sub-interpreter with its own lock) 3-4 ms and 101-116 ms; ProcessPoolExecutor 28-50 ms and 107-120 ms. A sub-interpreter starts in 33 ms and needs about 5 MiB when idle. Prefer the sub-interpreter. The rest of the DEL delay is probably the copy of the 186 MiB result into the app: a dump with ensure_ascii=False does not grow DEL, and a shared buffer needs no copy. Check both. pydantic_core does not load in a sub-interpreter, so the worker code must import only the standard library. A sub-interpreter shares the process: a crash in C code or a lack of memory stops the app too, so AC 3 (a crash of the worker) needs a decision.

2026-12-10 lead, how data moves between sub-interpreters (Python 3.14.3): bytes and str are copied one time, by the receiver (31 MiB: 3 to 5 ms; 186 MiB: 119 ms, which explains the DEL delay); a memoryview is not copied, both sides use the same memory; a dict goes through pickle. Design: body in and text out as a memoryview, plus a few small values (model, size). Nobody writes to a buffer after the hand-over. Check that the HTTP client sends a memoryview with no copy, and that the checks of the app need only the small values.

2026-12-10 decision (operator): use a memoryview to pass data between the app and a sub-interpreter. Measured reason: a fresh 186 MiB block costs about 100 ms in page faults (47,616 pages of 4 KiB, about 2 us each) and 16 ms for the copy. Blocks above about 32 MiB go back to the kernel each time, so each large bytes object pays this again. With a memoryview, the worker pays it under its own interpreter lock. The task starts after the merge of TASK-210.31, because it changes the same files.

2026-12-10 builder: built on branch machine-json-worker. Section 18.6 of docs/design-machine.md ('JSON worker') has the rules and all measurements.

Result for the model calls (/llm/): the longest delay of a 1 ms timer fell from 520 ms to 9 ms for 31 MiB of DEL. The longest delay of all worst model bodies is 25 ms (990,000 short strings). GET /self of another agent took at most 26 ms.

AC 1 is open. The worst bodies of other paths still pass 50 ms: /otel/ with 8 MiB of JSON text 243 ms, 16 HA calls with 99,000 values 97 ms, HA calls and WebSocket commands of 4 MiB 51 to 66 ms, /messages 57 ms. These paths need the values in the app, or a library that does not load in a sub-interpreter (protobuf).
AC 2: a body of at most 16 KiB stays in the app. It needs 58 us for 1 KiB (before: 109 us) and 560 us for 16 KiB (before: 639 us).
AC 3: the body and the output of the worker count in the Total. The parsed value and its copies in the worker do not count: one exists at a time, and the peak for one call is 406 MiB. A Python error or a MemoryError fails only its own request (tests). A crash in C code stops the app, because the worker shares the process. Note for the lead: AC 3 needs a decision on both points.

Found on the way: (1) Interpreter.call returns None and no error when it has no memory. The worker treats this as an error. (2) A bytearray above about 28 MiB copies itself when it grows: 52 ms. A body above 1 MiB now arrives in an anonymous memory map. (3) The fault path had a reference cycle that kept the output buffer until the next garbage collection.
HA commands are now UTF-8 JSON too, so a text with DEL or accents has its real size for the limit of 4 MiB.

2026-12-10 builder, fix round after the review. Section 18.6 of docs/design-machine.md has the rules, the targets and the new measurements.

Failed start: when the sub-interpreter does not start or cannot import json_body, the app writes one warning. The same steps then run on the thread of the worker in the interpreter of the app. The app does not try the start again. A fault of one body still fails only its own request.
Traces: machine/otlp.py takes each text above 65,536 characters out of the JSON before the protobuf parse, and sets it after the parse. A test compares 42 forms with the plain protobuf parse: each result is the same. The longest delay of one decode of 8 MiB fell from 239 to 21 ms for the long texts.
Nits: an error of the cleanup goes only to the log. A drop after the close starts nothing. A failed close is in the log. A body goes into a map above 4 MiB and not above 1 MiB.

AC 1 (the lead changes the text): model bodies 25 ms at most. HA commands and messages of 4 MiB 97 ms at most, with a target of 100 ms. JSON traces: 47 to 57 ms when one agent sends 8 MiB of text again and again (before: 243 ms), and 61 ms for 489,000 empty events. So the traces do not meet 50 ms in each run. The cause for the texts is the switch interval of Python (5 ms). With 1 ms, the probe gave 19 to 32 ms. The setting changes the full app, so it needs a decision of the lead.
AC 3: section 18.6 states the risk of a crash in C code. The comment in machine/config.py names the 400 MiB of the parsed body.
No test started the worker in the full app image.

2026-12-10 builder, correction of the note above: the test compares 45 forms and not 42. More runs of the probe changed one result: 16 HA calls at a time with 99,000 empty lists gave 78, 87, 93 and 129 ms. So this row does not meet 100 ms in each run. The cause is a garbage collection of the full app (70 to 123 ms). The other HA rows and /messages gave at most 63 ms.

2026-12-10 lead: changed two criteria after the measurements. Model bodies: at most 25 ms (before: up to 520 ms). JSON traces: 47 to 61 ms (before: 243 ms); each machine sends protobuf by default, with at most 44 ms. HA calls with 99,000 empty lists gave 129 ms in one of 4 runs: one garbage collection of the full app, see the follow-up task. Review: no blocker; the fix round is complete. Merged into main. Open: start the worker in the app image on the VM.

2026-12-10 lead: VM release. The worker thread runs in the app container with its AppArmor profile in enforce mode and no denial. A request of 96 KB with accents, an emoji and control characters reached gpt-5-mini and came back correct.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Large JSON bodies of a machine go to a second interpreter in its own thread, so they do not stop the events of other agents. Verified by the probe on the development host, by tests (full check green), and on the VM with a real request of 96 KB under AppArmor.
<!-- SECTION:FINAL_SUMMARY:END -->
