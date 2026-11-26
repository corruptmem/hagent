---
id: TASK-62.2
title: Evaluate provider-native compaction for epochs
status: To Do
assignee: []
created_date: '2026-11-26 00:48'
labels:
  - turns
  - history
dependencies: []
parent_task_id: TASK-62
ordinal: 73000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
OpenAI responses.compact (Pydantic AI CompactionPart) compacts with the provider's encrypted state. Evaluate it as the epoch compaction for OpenAI fallbacks, next to TASK-60 carried reasoning, and adopt it if it keeps the summary searchable and the prompt cache stable.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Spike result in an ADR: behaviour, cost, cache effect, interaction with carried reasoning and forks, searchability of the compacted epoch
- [ ] #2 If adopted: used for OpenAI fallbacks with the summary model as the fallback for other providers; tests
<!-- AC:END -->
