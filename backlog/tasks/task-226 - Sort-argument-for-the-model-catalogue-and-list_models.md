---
id: TASK-226
title: Sort argument for the model catalogue and list_models
status: To Do
assignee: []
created_date: '2026-12-09 16:00'
labels: []
dependencies: []
priority: low
ordinal: 288000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The research for TASK-222 proposed a sort argument (price or operator tier) for GET api/models/catalogue, self.list_models and llm.list_models. TASK-222 left it out: a default sort by price would change the current order of the route and the tools. An agent that compares models for one job must sort the list itself. Follow-up of the batch 8 review (N7).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 GET api/models/catalogue, self.list_models and llm.list_models take an optional sort argument (for example price or tier); without it the order is unchanged
- [ ] #2 docs/api.md describes the argument
- [ ] #3 Tests cover each sort value and the default order
<!-- AC:END -->
