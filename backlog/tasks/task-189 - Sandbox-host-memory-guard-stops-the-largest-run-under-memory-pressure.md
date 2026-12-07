---
id: TASK-189
title: 'Sandbox: host memory guard stops the largest run under memory pressure'
status: To Do
assignee: []
created_date: '2026-12-07 02:25'
labels:
  - sandbox
dependencies: []
ordinal: 232000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Per-run limits cannot protect the HA host when several agents run at once (each can have a live worker, a command and a one-off worker). Read /proc/pressure/memory or MemAvailable and stop the largest sandbox run (with a limit note) when the host runs short. Found in the TASK-187 review.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The guard stops the largest sandbox run when host memory available or pressure passes a threshold, and the agent gets a memory note
- [ ] #2 Thresholds are settings with safe defaults; tests cover the decision
<!-- AC:END -->
