---
id: TASK-40
title: Reasoning effort per model and reasoning tokens in the Cost view
status: To Do
assignee: []
created_date: '2026-11-22 12:48'
labels:
  - feature
dependencies: []
priority: medium
ordinal: 43000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agent definitions name each model as provider and model only, so every call uses the provider's default reasoning effort. Reasoning tokens are a large part of output cost (more than half on a busy agent), and control turns often need less reasoning than review turns. Add an optional reasoning effort to each model reference of the definition (chat, decision where it applies, summary, review), map it to each provider's own parameter, and show reasoning tokens in the Cost view next to output tokens. Unset keeps today's behaviour.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each model reference in the definition accepts an optional reasoning_effort (provider-neutral values, validated); unset sends nothing new; docs/design.md, docs/api.md and the definition schema describe it
- [ ] #2 The OpenAI adapter and the OpenRouter adapter send the effort in each provider's own form; tests with fake providers prove the request shape for both and that unset sends no effort parameter
- [ ] #3 The effort applies to the turn kind of its model (chat turns, review turns, summaries), and the trace records the effort used for each provider call
- [ ] #4 The agent editor shows the field for each model with help text, and the help-text completeness test covers it
- [ ] #5 The Cost view shows reasoning tokens per agent and per day next to output tokens
- [ ] #6 An existing definition without the field loads and saves unchanged (no migration of stored definitions needed, or a tested migration if one is)
<!-- AC:END -->
