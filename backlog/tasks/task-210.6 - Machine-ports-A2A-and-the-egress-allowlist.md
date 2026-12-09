---
id: TASK-210.6
title: 'Machine ports, A2A and the egress allowlist'
status: To Do
assignee: []
created_date: '2026-12-08 18:07'
updated_date: '2026-12-09 01:50'
labels:
  - machine
  - security
dependencies:
  - TASK-210.3
references:
  - TASK-165
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
type: feature
ordinal: 266000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Exposed ports in the modes ui, api, a2a and webhook through the panel proxy; webhook needs an operator opt-in for each port. Agent calls over A2A with the peer allowlists of both agents. An egress proxy with an allowlist for each agent, default empty. Relate to TASK-165 (agent APIs).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A ui port shows in the operator UI with HA login; a webhook port works only after an operator opt-in
- [ ] #2 An A2A call between two allowed agents works; a call that an allowlist refuses fails and costs nothing (test)
- [ ] #3 A machine reaches only allowlisted hosts (test)
<!-- AC:END -->
