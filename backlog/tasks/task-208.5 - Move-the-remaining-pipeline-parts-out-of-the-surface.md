---
id: TASK-208.5
title: Move the remaining pipeline parts out of the surface
status: To Do
assignee: []
created_date: '2026-12-09 02:40'
labels:
  - harness
  - app
dependencies:
  - TASK-208.2
parent_task_id: TASK-208
priority: medium
ordinal: 273000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the TASK-208.2 review (S1-S3). The surface still holds or imports pipeline parts: the forks (router/forks.py, _run_fork_body, _fork_answered, _fork_marker), router/rules.py (RuleStage, RuleOutcome, HandlerStep, RuleRequest, NoRules), the pipeline tools (tools/pipeline_tools.py, the pipeline part of tools/executor.py and store_tools.py), the automatic rollback (guardrails/rollback.py), the follow-up and test-turn handling of the router. HarnessRun.record_turn takes a pipeline TurnResult (harness/interface.py names a pipeline type). The router builds PipelineHarness itself with a function-level import (cycle). Surface modules also import code-harness internals (outputs -> code.declarations, pins, envs, inspection, diagnostics).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 harness/interface.py names no harness type; record_turn takes neutral data (turn id and follow-ups)
- [ ] #2 app.py binds the pipeline harness, as it binds the code runtime; the router imports no pipeline module
- [ ] #3 The forks, the rule stage types, the pipeline tools and the automatic rollback live in the pipeline harness, with no behaviour change
- [ ] #4 A transitive import test (stopping at app.py, excluding TYPE_CHECKING) proves that no harness reaches another harness through surface modules
<!-- AC:END -->
