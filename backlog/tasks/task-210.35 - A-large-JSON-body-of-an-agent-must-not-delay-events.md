---
id: TASK-210.35
title: A large JSON body of an agent must not delay events
status: To Do
assignee: []
created_date: '2026-12-10 17:48'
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
