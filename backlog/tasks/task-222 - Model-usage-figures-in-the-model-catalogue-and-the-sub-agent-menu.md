---
id: TASK-222
title: Model usage figures in the model catalogue and the sub-agent menu
status: To Do
assignee: []
created_date: '2026-12-09 14:08'
labels:
  - providers
  - code-agents
dependencies:
  - TASK-172
priority: medium
ordinal: 284000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the TASK-172 finding (docs/research/2026-12-09-model-performance-data.md, follow-ups 1 and 3): a usage block per model and purpose (7 and 30 days) from provider_calls on GET api/models/catalogue, self.list_models and llm.list_models (aggregate over all agents, no agent ID; each metric null below 20 calls, the call count always shown; errors by class; an index on (model, purpose, started_at); a 10-minute cache; docs/api.md). The delegate_task model menu gets the tier and the code_sub_agent cost per call in its note, and delegate_task and llm.ask get one instruction line.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The catalogue route and both list_models tools return the usage block per model and purpose (test)
- [ ] #2 The query uses the new index and is cached (test)
- [ ] #3 The delegate_task menu note shows the tier and the sub-agent cost per call (test)
<!-- AC:END -->
