---
id: TASK-42
title: >-
  Rule simulation for agents: coverage, match explanations, template tests and a
  shadow state
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-22 14:09'
updated_date: '2026-11-22 14:15'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 1150: rebuild rules with the state shadow (copy rule_versions and rule_stats out and back with column lists, as 1131 did); add rule_shadow_runs; add rule_backtests.answered and rule_backtest_cases.seen. Migration test with foreign_key_check.
2. Backtest coverage: Case.answered and Totals.answered; coverage = matched/candidates in backtest_json; for no_match cases record 'seen' (inputs, data, context, and the scoped states of the entity IDs that the match template names, read from the AST). Summary of self.backtest_rule adds coverage and up to 5 unmatched samples.
3. Template test tool self.test_template: template text or rule_id+part, kind sets the variables; current state (scoped view, current inputs) or one recorded past invocation of the agent (overlay, fixed clock, recorded context of the rule). No executor calls, bounded length, output and time. Owner check in authorize.
4. Shadow state: RuleStore.shadow_rules; BacktestComponent.try_rules keeps a scoped snapshot when no active rule answered; router calls start_shadow after an ok agent turn (not dry run); ShadowRunner runs DryRunEvaluator with the snapshot and the turn result, records rule_shadow_runs, budget check for decision and python, one run per rule, cancel on stop. Shadow rules never enter the active search.
5. Self tool self.set_rule_state (active, shadow, off); API state route accepts shadow; shadow figures in version_extras; memory.rule_stats without rule_id returns coverage over 'days'; API coverage route; Inspect Rules UI shows shadow figures and coverage.
6. Docs: design 10.1, 10.4, 10.7, new 10.9 simulation loop; api.md; tool descriptions. Tests for each part, incl. no HA writes from shadow and simulation.
7. git merge impl2, mise run check.
<!-- SECTION:PLAN:END -->
