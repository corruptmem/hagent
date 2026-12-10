---
id: TASK-231.6
title: Knowledge stores and the embedding model for each agent type
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 06:16'
updated_date: '2026-12-10 20:57'
labels:
  - app
  - knowledge
dependencies: []
parent_task_id: TASK-231
ordinal: 319000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided on 2026-12-09 that each agent type (harness) has its own knowledge stores and its own embedding model. Vectors of one type need no compatibility with another type. Today the app has one embedder and one embedding model, and a shared store can attach to agents of each type (found in TASK-231.5). Document embedding charges the budget of the agent type of the store, and the budget of calls of no agent (no_agent_daily_budget_usd) goes away. Machine agents have no stores. Write an ADR first.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An ADR records the decision and the migration of existing stores and vectors
- [ ] #2 Each store belongs to one agent type; an agent attaches only stores of its own type (test)
- [ ] #3 Each agent type that uses stores has its own embedding model setting; a change re-embeds only the stores of that type (test)
- [ ] #4 Embedding cost charges the budget of the agent type; no_agent_daily_budget_usd is removed with a migration of its stored value (test)
- [ ] #5 The Knowledge settings page of each type shows only that type's model and counts
<!-- AC:END -->
