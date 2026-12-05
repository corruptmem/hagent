---
id: TASK-157
title: Remove the per-agent model allowlist; agents may use any model the app knows
status: To Do
assignee: []
created_date: '2026-12-05 00:54'
updated_date: '2026-12-05 00:56'
labels: []
dependencies:
  - TASK-156
ordinal: 200000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator wants agents to call any model that the app knows (the TASK-156 catalogue, the built-in tables and the price data), without a per-agent allowlist (guardrails.models). The installation setting allowed_models stays as the operator backstop, and the cost budget is the cost guardrail.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 guardrails.models and its per-model price limits are removed from the definition, the core, agent.toml and the UI; a store migration removes them from stored definitions and pipeline versions
- [ ] #2 self.ask_model, the pipeline decision model, handler models and job models accept any model the app knows; an unknown model fails with a clear error before any provider call
- [ ] #3 allowed_models, the budget and the sub-agent rules still apply; scope tests prove an unknown or disallowed model never reaches the provider
- [ ] #4 docs/api.md, docs/design.md and the agent skill texts updated
- [ ] #5 Agents can list the available models with prices, context window and reasoning support through a read-only self tool and the client library
<!-- AC:END -->
