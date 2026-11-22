---
id: TASK-51.5
title: Sub-agents under shared guardrails
status: To Do
assignee: []
created_date: '2026-11-22 23:42'
labels:
  - feature
dependencies:
  - TASK-51.1
  - TASK-51.4
  - TASK-51.2
parent_task_id: TASK-51
priority: medium
ordinal: 59000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md. A parent agent creates, changes and deletes sub-agents and sets their fallback model, instructions and skills; each sub-agent owns its pipeline. Shared guardrails: spend counts to the parent budget; scopes and model allowlist at most the parent's; nesting only if the parent core allows a depth. Tools to send messages to a sub-agent and read its results and trace. A sub-agent handler type in the parent pipeline. Failures go to the parent's next handler and finally its fallback.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Create/change/delete sub-agents through tools; a sub-agent can never exceed the parent's scopes, allowlist or budget (tests)
- [ ] #2 Message, read-result and read-trace tools; sub-agent handler; failure propagation (tests)
- [ ] #3 Sub-agents see the parent's agent-written skills; UI shows the agent tree
- [ ] #4 docs updated; mise run check passes
<!-- AC:END -->
