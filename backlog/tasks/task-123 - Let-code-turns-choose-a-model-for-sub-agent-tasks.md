---
id: TASK-123
title: Let code turns choose a model for sub-agent tasks
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 08:20'
updated_date: '2026-12-02 13:17'
labels: []
dependencies:
  - TASK-109
priority: medium
type: feature
ordinal: 166000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-02. Sub-agents (delegate_task, run_workflow) always run on the agent's summary model (helper_agent uses side_model(PURPOSE_SUB_AGENT)). Enable the harness SubAgents models menu (and the workflow equivalent if the harness has one) so the delegating model can choose a model per task. The menu holds the chat model, the summary model and the models of the installation allowed-models list (TASK-109), each with a one-line note on what it suits; the default is the agent's own chat model. Every choice is checked against the installation allowed-models list and the agent's own list, metered under the sub-agent purpose with the chosen model, and visible in the turn footer and the transcript (TASK-104 model labels). Agent-defined sub-agent files stay off. The choosing-a-model library skill (TASK-115) is the guidance.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A model outside the installation or agent allowed list is refused before any request; a test proves it
- [x] #2 The chosen model is metered and shown per call in the transcript and the turn footer
- [x] #3 Docs, help text and a changes/ fragment
- [x] #4 delegate_task (and run_workflow helpers if supported) take an optional model from a menu of allowed models; the default is the agent's own chat model (operator decision), not the summary model
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Helper agent (delegate_task, run_workflow) runs on the agent chat model with purpose code_sub_agent (CapabilityParts.helper_model).
2. model_menu(definition, build): chat, summary and guardrails.models entries, each with a note; only models that AgentDefinition.allows_model allows and that the provider builds (installation allowed_models raises ModelNotAllowedError); one model = no menu.
3. Pass the menu to harness SubAgents(models=...). DynamicWorkflow has no menu in harness 0.77, so run_workflow helpers use the chat model only.
4. Transcript: the step of a delegate_task call shows the model it picks (frontend stepModel); the footer already groups calls by purpose and model.
5. Tests, design doc row, help text, changes/TASK-123.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator 2026-12-02: the default model of a sub-agent is the same model as the agent itself (its chat model). The helper's own default changes too, also without a menu choice.

Implemented. Harness SubAgents model menu (keys <provider>/<model>, ModelOption with a note). A key off the menu returns 'Unknown model ...' as the tool result before any request (test_sub_agent_models.py). Menu models are built through the model factory, so the installation check of ProvidersService.check_allowed drops a refused model, and each pick is metered as code_sub_agent with its own model. Price limits of guardrails.models entries do not apply to sub-agent calls (they apply to handler calls); the cost budget still does. The choosing-a-model skill (TASK-115) is not in this branch; the menu notes are generic. Touched tests pass: test_sub_agent_models, test_code_capabilities, test_retry_layers, test_code_compaction_steps, test_code_conversation, test_changelog, frontend steps and help tests; mypy clean.

Review fixes: model_menu skips an entry on any ProviderError (for example a missing API key), so one bad allowlist entry does not stop the turn. An allowlist entry with a price limit stays off the menu (fail closed: the helper path does not check price limits). The step of a sub-agent call uses the purpose lookup only when the turn has one model for that purpose, so a call with no pick never shows a picked model. Tests added for both; touched tests, frontend steps test and mypy pass.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Sub-agents (delegate_task, run_workflow) run on the agent's chat model; delegate_task picks from a menu of the chat model, the summary model and allowed guardrails.models entries that the installation allows; an unknown model is refused before any request; the step shows the picked model. Full check passed. Released in 0.5.26.
<!-- SECTION:FINAL_SUMMARY:END -->
