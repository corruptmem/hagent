---
id: TASK-210.34
title: 'Machine default agent: findings from the first real-model run on the VM'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 16:16'
updated_date: '2026-12-10 16:16'
labels:
  - machine
dependencies: []
parent_task_id: TASK-210
ordinal: 324000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-210.19 AC 2 on the VM (2026-12-10, gpt-5-mini, agent 'Machine AC2 210.19', now off). The default agent posted by itself, asked a question with choices, made a correct scope request, and followed a brief change. Findings:
1. After an approved scope request, the request_decision turn read the weather entity (the shell call returned it) but posted nothing: the final text of a turn that is not a message or an answer goes nowhere. The operator asked a question and got no answer.
2. Each definition_changed wake posts a chat message such as 'No action required'. This is noise.
3. A change of the definition field 'instructions' (not the brief, which is operator_instructions) also wakes the agent, and the agent thinks it means /etc/hagent-agent/instructions.md. Decide what 'instructions' means for a machine agent, and hide or remove it if it has no use.
4. HA reads through the shell (curl to /ha/) count as ha_calls 0 in the turn: the shell does not send traceparent for curl.
5. GET chat/timeline shows cost_usd 0.0 and model_calls null for a machine turn; machine/turns has the right values.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A turn caused by a request decision, a trigger or a wake that ends with text for the operator posts it; a test covers the request_decision case
- [ ] #2 A definition_changed wake posts nothing unless the agent has something to tell the operator (test)
- [ ] #3 The meaning of the field instructions for a machine agent is decided and the UI and the wake follow it
- [ ] #4 HA calls from shell commands of a turn count under that turn
- [ ] #5 The chat timeline shows the cost and the model calls of a machine turn
<!-- AC:END -->
