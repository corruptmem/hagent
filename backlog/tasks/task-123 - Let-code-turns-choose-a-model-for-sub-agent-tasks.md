---
id: TASK-123
title: Let code turns choose a model for sub-agent tasks
status: To Do
assignee: []
created_date: '2026-12-02 08:20'
labels: []
dependencies:
  - TASK-109
priority: medium
type: feature
ordinal: 166000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-02. Sub-agents (delegate_task, run_workflow) always run on the agent's summary model (helper_agent uses side_model(PURPOSE_SUB_AGENT)). Enable the harness SubAgents models menu (and the workflow equivalent if the harness has one) so the delegating model can choose a model per task. The menu holds the chat model, the summary model and the models of the installation allowed-models list (TASK-109), each with a one-line note on what it suits; the default stays the summary model. Every choice is checked against the installation allowed-models list and the agent's own list, metered under the sub-agent purpose with the chosen model, and visible in the turn footer and the transcript (TASK-104 model labels). Agent-defined sub-agent files stay off. The choosing-a-model library skill (TASK-115) is the guidance.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 delegate_task (and run_workflow helpers if supported) take an optional model from a menu of allowed models; the default is the summary model
- [ ] #2 A model outside the installation or agent allowed list is refused before any request; a test proves it
- [ ] #3 The chosen model is metered and shown per call in the transcript and the turn footer
- [ ] #4 Docs, help text and a changes/ fragment
<!-- AC:END -->
