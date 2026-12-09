---
id: TASK-195
title: >-
  Direct Anthropic provider with on-demand compaction, and a compaction
  comparison on recorded histories
status: To Do
assignee: []
created_date: '2026-12-07 09:14'
updated_date: '2026-12-09 02:09'
labels:
  - feature
  - waiting-operator
dependencies:
  - TASK-194
priority: medium
ordinal: 238000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
hagent reaches Claude models only through OpenRouter, whose OpenAI-style chat API cannot carry Anthropic on-demand compaction (beta compact-2026-09-04). Pydantic AI 2.79 supports it in AnthropicModel (profile supports_compaction_on_demand for Opus/Sonnet/Haiku 5.5). With a direct provider, the existing NativeCompaction and TASK-99 pre-expiry compaction would give Claude agents a model-written summary read from the warm cache in place of a reset. Public evidence is mixed: a searchable record beats summary-only context on recall (arXiv 2611.39334), self-summary beats discarding strategies (arXiv 2610.31778), and summary plus archive search scored best in one test (hermes-agent PR 135322). No public study compares summary plus work log against reset plus work log for long-running agents, so hagent measures it before it switches. Do not start without the operator's direction; it needs an Anthropic API key.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Provider 'anthropic' in providers/chat.py builds Pydantic AI AnthropicModel with a key from the KeySource; prices, cache lifetimes (5m/1h write multipliers) and cache markers work in the meter; settings and UI list the provider
- [ ] #2 Claude models on the anthropic provider report supports_native_compaction, so NativeCompaction and the TASK-99 pre-expiry compaction apply to them; OpenRouter models keep the reset
- [ ] #3 Measure on live use whether the compaction request reads the prompt cache at the cached price; record the result in the design doc
- [ ] #4 Credit and spend: the low-credit watcher (TASK-186) handles a provider with no balance endpoint without false warnings
- [ ] #5 Comparison: reuse the TASK-122 evaluation on recorded histories. At recorded compaction points, compare (a) reset plus work log and (b) on-demand summary plus work log: answers to questions about earlier work, follow-on task success where replayable, and cost per compaction and per next turn. Report the numbers to the operator before any default changes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-09: waits on the operator.
<!-- SECTION:NOTES:END -->
