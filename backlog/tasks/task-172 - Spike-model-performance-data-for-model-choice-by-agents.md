---
id: TASK-172
title: 'Spike: model performance data for model choice by agents'
status: To Do
assignee: []
created_date: '2026-12-06 02:54'
labels:
  - research
  - code-agents
  - providers
dependencies: []
priority: low
ordinal: 215000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agents can list the models they may use with llm__list_models / hagent.llm.list_models (TASK-157): provider, model, context window, prices, reasoning efforts, allowed. The list has no performance measure, so an agent that picks a model for a sub-agent or a job sees only price. This spike finds out which performance data hagent can give and how. Options to study: (1) measured by hagent from the meter rows (time to first token, output tokens per second, error and timeout rate, cache hit ratio, cost per call and per job, turn outcome, goal verifier acceptance, trajectory judge steering), per model over 7 and 30 days; (2) external benchmark scores (sources, licence, update cost, fit for these jobs); (3) an operator-set quality label (for example light, standard, heavy) in the settings. Also study whether llm__list_models should be in the eager tool set, and an instruction line that points to it when the agent picks a model.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A written finding (task notes or a docs page) compares the three options: data available, accuracy, bias (a model used only for light jobs looks cheap and fast), cost to build and keep, privacy (no home data leaves the installation).
- [ ] #2 A measured sample from the live meter data shows the per-model metrics of option 1 for the current models, so the operator can judge their use.
- [ ] #3 The finding recommends a design (route fields, tool output, instruction text) and lists follow-up tasks; no production code changes in the spike.
<!-- AC:END -->
