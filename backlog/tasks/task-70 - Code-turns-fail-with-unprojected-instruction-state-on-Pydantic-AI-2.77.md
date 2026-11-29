---
id: TASK-70
title: Code turns fail with unprojected instruction state on Pydantic AI 2.77
status: To Do
assignee: []
created_date: '2026-11-29 23:32'
labels:
  - code-first
  - bug
dependencies: []
priority: high
ordinal: 109000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live on 0.5.4 (2026-11-29 23:00 UTC), the first scheduled turn of the code agent after the upgrade failed after 26 s with: UserError: `InstructionDeltaPart` and `InstructionBaselinePart` must be projected before calling this model. Call `model.prepare_messages(messages)` first and pass the result. `Agent` does this for you. The previous turn (0.5.3, Pydantic AI 2.68) ended ok; the history continues from the step store in the tree. The raise is in pydantic_ai/models/__init__.py (_unprojected_instruction_delta_error). Some path calls a model directly with messages that hold instruction state: a model wrapper of ours (MeteredModel, RetryingModel, PurposeModel) that does not forward prepare_messages, the compaction (SummarizingCompaction, provider compact_messages), a helper capability (advisor, judge, refine, smart search, sub-agents, workflow), or the continue-from-history path.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A test reproduces the error: a code turn with every capability on that continues from a persisted history holding instruction state, through the real model wrappers, and fails without the fix
- [ ] #2 The fix projects instruction state in the right place (prefer the built-in prepare_messages path), and the test passes on every capability path that calls a model
- [ ] #3 Pipeline turns keep working, and a test proves it
<!-- AC:END -->
