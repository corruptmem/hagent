---
id: TASK-210.37
title: >-
  Default machine agent: use the prompt cache for Anthropic models, and keep it
  between the kinds of turn
status: To Do
assignee: []
created_date: '2026-12-10 21:15'
labels:
  - machine
dependencies: []
parent_task_id: TASK-210
priority: medium
ordinal: 329000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Measured on the VM on 2026-12-10 with gpt-5.6-luna and a history of about 48,000 tokens. The first call after a change between a chat turn and a background turn reads nothing from the cache, because the two kinds have different tools before the history. Such a call costs about 0.012 USD; a call with the cache costs about 0.001 USD. A change of the brief has the same effect. TASK-210.34 accepted this cost for a model at 0.25 USD for 1 million tokens. But the default agent sets no cache marks for Anthropic, so each call of an Anthropic model pays the full price of the history: at 3 USD for 1 million tokens, 48,000 tokens cost about 0.14 USD for each call.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The default agent sets the cache marks of Anthropic models with the built-in settings of Pydantic AI, and the second call of a turn reads the history from the cache (test of the request)
- [ ] #2 A chat turn after a background turn has the same start of the prompt, or the design states with numbers why it does not (test or measurement)
- [ ] #3 The app records show the cache tokens of both providers for the turns of the default agent
<!-- AC:END -->
