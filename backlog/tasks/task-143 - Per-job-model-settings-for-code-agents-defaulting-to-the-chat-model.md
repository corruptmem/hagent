---
id: TASK-143
title: 'Per-job model settings for code agents, defaulting to the chat model'
status: To Do
assignee: []
created_date: '2026-12-04 12:38'
labels:
  - app
  - models
dependencies: []
priority: medium
ordinal: 186000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Code agents send several jobs to one shared summary model (models.summary): turn history compaction (TieredCompaction summary), chat epoch compaction, the capability model calls (advisor, judge, smart search, file understanding) and the goal verifier. The operator wants to choose a model for each job separately. Each job gets its own optional model setting. An unset job uses the chat model of the agent, not the summary model.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A code agent definition has one optional model setting for each job: turn compaction, chat compaction, advisor, judge, smart search, file understanding, goal verifier (names to fit the existing models table)
- [ ] #2 An unset job runs on the chat model; models.summary no longer applies to code agents, and existing code agents move to the chat model for every job unless a job is set (migration or documented load rule)
- [ ] #3 Each job model passes the same allowlist, price-limit, provider and reasoning checks as the summary model did, and its calls keep their own meter purpose
- [ ] #4 Pipeline agents keep models.summary unchanged
- [ ] #5 Ownership and validation of the new settings match models.summary today (who can edit them, the judge check of agent.toml core changes, bounds for sub-agents)
- [ ] #6 The management UI and API show and edit the per-job models in the existing agent model settings; docs/api.md, docs/design.md and docs/design-code-first.md describe them
- [ ] #7 Tests cover the default to the chat model, an explicit job model, the checks, and the migration of an agent with a summary model
<!-- AC:END -->
