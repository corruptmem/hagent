---
id: TASK-70
title: Code turns fail with unprojected instruction state on Pydantic AI 2.77
status: In Progress
assignee:
  - '@builder'
created_date: '2026-11-29 23:32'
updated_date: '2026-11-29 23:50'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Reproduce: a code turn with each capability on, through the real model chain on a fake OpenAI API, continues from a persisted history and triggers the provider compaction.
2. Fix at the model boundary: project the history with prepare_messages in MeteredModel.compact_messages. Keep the stored history canonical.
3. Prove the tiered (pipeline) path still works.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Root cause: NativeCompaction (Pydantic AI 2.77) passes the canonical CompactionView history to Model.compact_messages, by design, because the result becomes the stored history. That history holds InstructionBaselinePart and InstructionDeltaPart records. OpenAIResponsesModel._responses_compact maps it with no prepare_messages, so _map_model_request raises the UserError. AnthropicModel.compact_messages has the same gap. The default chat model (openai gpt-5-mini) compacts on demand, so a code turn on it takes this path when its context passes the compaction target (CompactAtTarget).
Not the cause: the wrappers (MeteredModel, RetryingModel, PurposeModel, CompactionPurposeModel) forward prepare_messages through WrapperModel. The advisor, judge, smart search, sub-agents, workflow and SummarizingCompaction call their models through Agent, which projects.
Why the tests missed it: test_a_long_turn_with_provider_compaction replaces compact_messages with a stub, so the real adapter never ran.
Fix: MeteredModel.compact_messages projects the request context messages with self.wrapped.prepare_messages(messages, model_request_parameters) before the provider call. It is a shim for the upstream gap: if Pydantic AI later projects inside compact_messages, remove it (a second projection is not known to be safe).
Tests (app/tests/test_code_instruction_state.py): each-capability code turn on the real chain (CompactionPurposeModel, RetryingModel, MeteredModel, HagentResponsesModel on a fake OpenAI API, small turns.max_tokens); a narrow compact_messages test on a FileStepStore history; NativeCompaction on the real chain; two pipeline turns through RetryingChatModels. The first three fail without the fix with the live UserError. mise run check passes (3754 passed).
Not verified: the live agent's provider and history. The brief excluded HA access. The default model and the error text match this path. Commit 536cd67.
<!-- SECTION:NOTES:END -->
