---
id: TASK-255.3
title: 'App: remove the pipeline harness'
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-18 22:22'
updated_date: '2026-12-18 22:30'
labels:
  - machine
  - app
  - cleanup
dependencies: []
parent_task_id: TASK-255
ordinal: 381000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Remove the pipeline harness: pipeline/, the rule engine and backtests, sub-agents, forks, the manage tools of pipelines and the pipeline guardrails, with their routes, settings, frontend screens and tests. A new migration drops the pipeline tables. A database with pipeline agents still loads: the app reports such an agent as unsupported and does not crash.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No module, route, setting or screen of the pipeline harness remains
- [ ] #2 A new timestamp migration drops the pipeline tables; old migrations stay
- [ ] #3 A test proves that a stored agent of a removed kind does not stop the app start
- [ ] #4 The touched tests, ruff and mypy pass
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Move the parts of pipeline/ that other harnesses use out of it: provider_chat_model (router/providers), ModelAccess ask/decide/list_models for llm.* of code agents.
2. Unwire app.py: drop PipelineComponent, rules, backtests, turns, guardrails rollback, forks, pipeline retention, sub-agent parent/child service (keep peers), manage tools if pipeline-only. Rewire sandbox/workspace defaults off pipeline settings.
3. kinds.py: drop the PIPELINE descriptor. Split DEFAULT_KIND: LEGACY_KIND 'pipeline' for stored rows with no kind; new agents default by descriptor order.
4. Agent reads skip rows of an unregistered kind (agents.kind column); the app logs them and the list API reports them as unsupported. Test with a seeded pipeline row and a no-kind row.
5. Delete pipeline/ and other pipeline-only code found by ruff/mypy/pytest --collect-only; delete pipeline tests; frontend harnesses/pipeline and its screens; docs/api.md routes.
6. New timestamp migration drops the pipeline-only tables and the pipeline.* settings rows; old migrations stay.
7. changes/TASK-255.3.md; ruff, mypy strict, touched tests, npm run check. Commit on rm-pipeline.
<!-- SECTION:PLAN:END -->
