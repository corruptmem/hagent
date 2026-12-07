---
id: TASK-203
title: Apply a narrower agent definition during a running turn
status: To Do
assignee: []
created_date: '2026-12-07 16:33'
labels: []
dependencies: []
priority: medium
ordinal: 246000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A narrower scope or a turned-off tool group applies only after the running turn ends; disable, delete and code_agents off already stop the turn (TASK-80). Found in the TASK-66.8 audit (66.8.2 review N4).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A narrower scope or a turned-off tool group takes effect at the next tool call of a running turn
- [ ] #2 A test proves an out-of-scope call after a mid-turn narrowing never reaches HA
<!-- AC:END -->
