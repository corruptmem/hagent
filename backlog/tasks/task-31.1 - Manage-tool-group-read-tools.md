---
id: TASK-31.1
title: 'Manage tool group: read tools'
status: To Do
assignee: []
created_date: '2026-11-21 21:24'
labels:
  - app
dependencies: []
references:
  - app/src/hagent_app/tools
parent_task_id: TASK-31
priority: medium
type: feature
ordinal: 32000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A new tool group `manage` gives an agent read access to the management data of the installation. It is the base of the admin agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The `manage` group has read tools for: agent definitions, versions and diffs; rules with statistics, backtests and trials; schedules and subscriptions; invocations and traces; history of any agent; knowledge stores, items and search; audit log; approvals; cost reports; installation settings with API keys masked; the HA catalogue (entities, areas, devices, services)
- [ ] #2 The group is off by default in every definition; the scope check refuses each manage tool for an agent without the group, and a test proves that such a call never reads the data (out-of-scope test)
- [ ] #3 Each tool returns data in a compact form with size limits, as the other tools do; the audit log records each call
- [ ] #4 Tests cover each tool and the refusal; tests do not need a live HA or a provider API
<!-- AC:END -->
