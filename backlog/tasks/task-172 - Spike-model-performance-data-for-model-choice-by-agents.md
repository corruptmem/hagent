---
id: TASK-172
title: 'Spike: model performance data for model choice by agents'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-06 02:54'
updated_date: '2026-12-09 14:06'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Read design (providers, catalogue, job models, allowed models) and the current code: catalogue, price table, meter columns, list_models.
2. Research public sources: benchmarks, leaderboards, provider model cards, OpenRouter model metadata and stats, genai-prices, Artificial Analysis, LMArena and others; freshness, machine-readability, licence.
3. Compare options 1-3 of the task (meter-derived, external scores, operator label) on data, accuracy, bias, cost, privacy.
4. Define the option-1 metrics as SQL over provider_calls; no live data in this spike (brief: no live HA), so AC#2 stays open with the query ready.
5. Write docs/research/2026-12-09-model-performance-data.md with recommendation, data model, route/tool/instruction design, follow-up tasks.
6. Commit on branch model-data; no merge.

7. AC#2: use the 14-day live meter sample from the lead (scratchpad, not committed); convert cost_pusd (pico-USD) to USD; summarise without agent names.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Finding: docs/research/2026-12-09-model-performance-data.md. Recommends option 1 (meter, per model and purpose) for speed, reliability and cost, plus option 3 (operator tier and note) for quality; no external scores. AC#2 sample: 25 groups, ~159k calls, ~USD 1000 over 14 days; it has no TTFT, error classes, turn outcome or verifier data (follow-up 5). Follow-ups listed in the finding, not created. Awaiting operator review.
<!-- SECTION:NOTES:END -->
