---
id: TASK-60
title: Carry encrypted reasoning across turns
status: To Do
assignee: []
created_date: '2026-11-26 00:28'
labels:
  - turns
  - history
dependencies: []
ordinal: 69000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
User decision (2026-11-26): carry the provider's encrypted reasoning from one turn of an agent into its later turns ('we never switch provider anyway'). Today each finished turn becomes one text history entry (request, inputs, tool names, status, result); reasoning, tool arguments and tool results are lost between turns, and turns re-derive or reverse earlier decisions. Pydantic AI 2.68 already requests reasoning.encrypted_content for OpenAI Responses models and keeps it in ThinkingPart.signature within a turn; the trace (messages_json) stores it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each later turn of the same epoch receives the encrypted reasoning of earlier turns of that agent in the form the provider accepts (replayed reasoning items), for the same provider and model only; a model or provider change, or a missing signature, falls back to today's text entries
- [ ] #2 The prompt prefix stays append-only, so the provider prompt cache still covers earlier turns; tested
- [ ] #3 A bound per turn and per epoch (definition setting, sensible default) limits the replayed reasoning; compaction (new epoch) drops it, and the summary keeps working; forks get the snapshot with the reasoning
- [ ] #4 Handlers, rules, backtests, shadow and trial runs are unchanged; dry runs never write reasoning into history
- [ ] #5 Spike result recorded: whether the provider actually uses reasoning replayed across turns (documented behaviour and a measured check plan), with the decision in an ADR
- [ ] #6 Docs (design 13.1, api, ADR) updated; tests need no provider
<!-- AC:END -->
