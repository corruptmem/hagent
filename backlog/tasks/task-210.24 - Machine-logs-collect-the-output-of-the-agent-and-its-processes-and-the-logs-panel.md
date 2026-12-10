---
id: TASK-210.24
title: >-
  Machine logs: collect the output of the agent and its processes, and the /logs
  panel
status: To Do
assignee: []
created_date: '2026-12-10 02:50'
labels:
  - machine
  - observability
dependencies:
  - TASK-210.22
parent_task_id: TASK-210
ordinal: 305000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator cannot see the output of a machine agent or of the processes it starts. The app collects the log output of the machine (the agent service and other services, through the Incus API, read-only) with a size cap and retention. The /logs panel shows it: source filter, a minimum log level control (Info, Warn, Error), and follow mode. Each entry has a small line with time, source and level and the message on the line below; warnings and errors have a coloured left edge. The design is the board 'Machine agent – /logs panel' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The app reads the machine log output only through the Incus API, with a cap on bytes and lines; a test proves the cap
- [ ] #2 The /logs panel filters by source and by minimum level, and follows new lines (test)
- [ ] #3 Log text from the machine is untrusted: it shows as text only, never as HTML (test)
- [ ] #4 Retention removes old log data with the other machine records
<!-- AC:END -->
