---
id: TASK-210.35
title: A large JSON body of an agent must not delay events
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 17:48'
updated_date: '2026-12-10 18:23'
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
- [ ] #1 A test or a probe sends the worst permitted bodies again and again, and an event of another agent is delayed by at most 50 ms on the development host
- [ ] #2 Small bodies do not become slower: they stay in the app process
- [ ] #3 The memory of the worker counts in the limits of TASK-210.31, and a crash of the worker fails only its own request
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 lead, first comparison on the development host (Python 3.14.3, one 31 MiB string, parse and dump together, delay of a 1 ms timer in the app thread, 4 runs, min to max): worker thread 70-92 ms for base64 and 401-498 ms for DEL; InterpreterPoolExecutor (one sub-interpreter with its own lock) 3-4 ms and 101-116 ms; ProcessPoolExecutor 28-50 ms and 107-120 ms. A sub-interpreter starts in 33 ms and needs about 5 MiB when idle. Prefer the sub-interpreter. The rest of the DEL delay is probably the copy of the 186 MiB result into the app: a dump with ensure_ascii=False does not grow DEL, and a shared buffer needs no copy. Check both. pydantic_core does not load in a sub-interpreter, so the worker code must import only the standard library. A sub-interpreter shares the process: a crash in C code or a lack of memory stops the app too, so AC 3 (a crash of the worker) needs a decision.

2026-12-10 lead, how data moves between sub-interpreters (Python 3.14.3): bytes and str are copied one time, by the receiver (31 MiB: 3 to 5 ms; 186 MiB: 119 ms, which explains the DEL delay); a memoryview is not copied, both sides use the same memory; a dict goes through pickle. Design: body in and text out as a memoryview, plus a few small values (model, size). Nobody writes to a buffer after the hand-over. Check that the HTTP client sends a memoryview with no copy, and that the checks of the app need only the small values.

2026-12-10 decision (operator): use a memoryview to pass data between the app and a sub-interpreter. Measured reason: a fresh 186 MiB block costs about 100 ms in page faults (47,616 pages of 4 KiB, about 2 us each) and 16 ms for the copy. Blocks above about 32 MiB go back to the kernel each time, so each large bytes object pays this again. With a memoryview, the worker pays it under its own interpreter lock. The task starts after the merge of TASK-210.31, because it changes the same files.
<!-- SECTION:NOTES:END -->
