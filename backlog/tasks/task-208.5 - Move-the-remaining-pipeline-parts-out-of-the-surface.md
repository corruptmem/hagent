---
id: TASK-208.5
title: Move the remaining pipeline parts out of the surface
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-09 02:40'
updated_date: '2026-12-09 08:25'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Write a transitive import detector (stop at app.py, skip TYPE_CHECKING, include parent __init__) and use its chains as the work list.
2. app.py builds and binds PipelineHarness and CodeHarness; the pipeline state (rules, turns, notices, prompt settings, review clear) moves from the router to the pipeline harness.
3. HarnessRun.record_turn takes neutral data (turn id, follow-ups); interface.py names no harness type.
4. Move router/rules.py into pipeline/ (no re-export shim).
5. Move the forks (slots, request, body, marker, answered) into the pipeline harness; the router keeps a generic run outside the lanes.
6. Move the pipeline tools, the rule tools and the author helper into pipeline/; app.py registers them.
7. Move guardrails/rollback.py and its component into pipeline/.
8. Commit the transitive import test; record remaining code-harness chains in a commented allowlist.
9. Update design.md 6.3; run the cross-cutting tests and the full suite; write the report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Commits 86588f65 (binding, record_turn, stage types, forks), e55f3d6b (rollback), 31ccff3a (tools split, common moves), 94a3f437 (reach test, design 6.3). The router imports no pipeline or code module. app.py binds PipelineHarness and CodeHarness. pipeline/forks.py, pipeline/stage.py, pipeline/tools.py, pipeline/rollback.py, pipeline/guardrails.py. The model tools (llm.*) stay in tools/model_tools.py. Shared helpers moved to common/ (triggers, author, decisions, errors). tests/test_harness_reach.py records 3 edges: harness.kinds -> machine.check (twice, TASK-210.4 owns machine) and outputs.component -> code.declarations. Full app suite: 5327 passed, 25 skipped. Not yet reviewed; ACs unchecked.
<!-- SECTION:NOTES:END -->
