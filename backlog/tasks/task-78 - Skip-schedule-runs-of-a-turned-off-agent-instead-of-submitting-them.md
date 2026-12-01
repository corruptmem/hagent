---
id: TASK-78
title: Skip schedule runs of a turned-off agent instead of submitting them
status: To Do
assignee: []
created_date: '2026-11-30 22:01'
labels:
  - scheduler
dependencies: []
priority: low
ordinal: 117000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The scheduler fires the schedule items and the minimum wake-up of a turned-off agent. The router then refuses each run with agent_off, and every run shows as a refused invocation error (seen live on a disabled agent with an hourly schedule). Fix: _fire_item and _fire_wake in scheduler/component.py check agent.enabled first and record one run with a skip status (for example skipped_agent_off), without a router submit, a warning or an invocation row. Event deliveries already drop with agent_unavailable.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A schedule item or minimum wake-up of a turned-off agent submits nothing to the router and records one skipped run,A test covers a schedule item and the minimum wake-up of a turned-off agent,Turning the agent back on makes the next due run fire normally
<!-- AC:END -->
