---
id: TASK-231.1
title: System health page and a status pill in the top bar
status: To Do
assignee: []
created_date: '2026-12-10 02:51'
labels:
  - frontend
  - app
dependencies: []
parent_task_id: TASK-231
ordinal: 314000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Every page gets a status pill in the top bar: Healthy, Slow or Stalled, and the current pause in ms, updated each second. Hover opens a popover with a live 40 s chart and now, average and slowest values, and a link to the System health page. The page shows responsiveness live, memory (free on the host, reserved memory, memory pressure and its limit), the database (in use, free space, write-ahead log), the code sandbox check with 'Check again', and stalls longer than the stall threshold. The stall threshold becomes milliseconds, default 500 ms ('Report a stall after (ms)'). Health moves out of Settings. The design is the board 'System health and Status badge' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The app serves a live responsiveness feed (one value each second) for the pill and the page (test)
- [ ] #2 The pill and popover show Healthy, Slow or Stalled from the feed, with the thresholds in the docs (test)
- [ ] #3 The page shows memory, database, sandbox check and stalls; Check again reruns the sandbox check
- [ ] #4 The stall threshold setting is in ms, default 500; an existing value in seconds migrates (test)
<!-- AC:END -->
