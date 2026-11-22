---
id: TASK-42
title: >-
  Rule simulation for agents: coverage, match explanations, template tests and a
  shadow state
status: To Do
assignee: []
created_date: '2026-11-22 14:09'
labels:
  - feature
dependencies: []
priority: high
ordinal: 45000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agents write rules with the self tools, but they cannot test a rule well before it affects the house. A draft rule never runs, an active rule acts for real (trial only adds a sample of comparison turns), and a backtest returns only disagreed, error and skipped cases: it does not show coverage or why cases did not match. Agents therefore either write rules so narrow that they never match, or do not write them. Give agents a simulation loop in review turns: coverage and per-case match explanations in backtests, a tool to evaluate rule templates against the current state, and a shadow state in which a rule runs on live invocations and is compared with the agent turn, without any effect. This is generic and serves any agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 self.backtest_rule (and the rules API backtest) reports coverage: cases considered, matched, answered, declined, and matched/considered; the model summary includes a sample of unmatched cases with the values the match template saw (inputs, context and the referenced entity states) so the agent can see why they did not match
- [ ] #2 A new self tool evaluates a template (match, action, result or agreement) in the rule template sandbox against the current state, or against one recorded past invocation, and returns the rendered value or the error; it writes nothing, uses the agent's scope, and is bounded in size and time
- [ ] #3 A rule can be in a new state shadow: on each live invocation it would match, the runtime evaluates it (with its context and action, python and decision actions included) but never applies its writes or result; the agent turn runs as normal and takes effect; the runtime records the rule result and agreement with the turn result through the agreement template
- [ ] #4 The self tools can set a rule to shadow, and promote a shadow rule to active; rule statistics, memory.rule_stats and the management UI show shadow matches, agreement rate and cost; the shadow state counts against the agent budget only for decision or python cost
- [ ] #5 memory.rule_stats (and the Inspect view) shows rule coverage over a period: the share of scheduled invocations answered by rules, so an agent can measure whether its rules help
- [ ] #6 Tool descriptions, docs/design.md section 10 and docs/api.md describe the simulation loop (draft, backtest with coverage, template test, shadow, active); tests with fake HA and fake providers cover each part, including that shadow and simulation never write to HA
<!-- AC:END -->
