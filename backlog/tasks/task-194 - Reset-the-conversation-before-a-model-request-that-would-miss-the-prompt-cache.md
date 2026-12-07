---
id: TASK-194
title: Reset the conversation before a model request that would miss the prompt cache
status: To Do
assignee: []
created_date: '2026-12-07 09:13'
labels:
  - feature
dependencies: []
priority: high
ordinal: 237000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A code agent conversation that resumes after its prompt cache expired pays a full cache write for the whole history on the next request (for example about $2 for a large Opus history). The operator decided: each model request of a code agent conversation that would not read the conversation cache runs a ResetCompaction (TASK-167) first, whatever the reason of the turn (chat message, trigger, wake, goal follow-up, operator turn) and whatever the cause of the miss. The reset makes no model call, keeps the current prompts, the newest messages and the focus, and the agent finds earlier work in its work log. This replaces the cold-cache path of the cost model in TASK-99 (precompaction.py): a cold cache never pays a provider compaction or a full rewrite of the history.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Before each model request of a code agent conversation, the app decides whether the request would read the conversation cache: not when the cache window of the model (lifetime_window, refusal.last_answer_at as in TASK-90/TASK-99) passed since the last request of the conversation, not when the model differs from the model of that request (TASK-161), and not on the other miss causes the builder can detect reliably (each listed in the design doc)
- [ ] #2 A request that would miss the cache runs the existing reset (StepsResetCompaction, same notice, kept messages and focus carry) before it is sent, for every turn reason and also for a request inside a turn after a long wait
- [ ] #3 No reset when the cache is warm, when the history holds nothing that a reset would remove, or for helper agents and other runs that start with no conversation history
- [ ] #4 The transcript shows the reset with its cause (cache expired, model changed, ...); the reset is logged and counted like other resets
- [ ] #5 A definition setting (capabilities) turns the behaviour off; default on
- [ ] #6 The TASK-99 cost model no longer prices a cold-cache provider compaction for the next turn; the warm pre-expiry compaction for providers with native compaction stays
- [ ] #7 Tests cover: expired cache resets for a chat turn and for a trigger turn, warm cache does not reset, model change resets, setting off does not reset, a request inside a turn after the window resets
- [ ] #8 design-code-first.md and the changelog describe the rule in ASD-STE100 style
<!-- AC:END -->
