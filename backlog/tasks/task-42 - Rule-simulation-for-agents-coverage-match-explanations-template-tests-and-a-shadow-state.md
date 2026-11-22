---
id: TASK-42
title: >-
  Rule simulation for agents: coverage, match explanations, template tests and a
  shadow state
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 14:09'
updated_date: '2026-11-22 15:01'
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
- [x] #1 self.backtest_rule (and the rules API backtest) reports coverage: cases considered, matched, answered, declined, and matched/considered; the model summary includes a sample of unmatched cases with the values the match template saw (inputs, context and the referenced entity states) so the agent can see why they did not match
- [x] #2 A new self tool evaluates a template (match, action, result or agreement) in the rule template sandbox against the current state, or against one recorded past invocation, and returns the rendered value or the error; it writes nothing, uses the agent's scope, and is bounded in size and time
- [x] #3 A rule can be in a new state shadow: on each live invocation it would match, the runtime evaluates it (with its context and action, python and decision actions included) but never applies its writes or result; the agent turn runs as normal and takes effect; the runtime records the rule result and agreement with the turn result through the agreement template
- [x] #4 The self tools can set a rule to shadow, and promote a shadow rule to active; rule statistics, memory.rule_stats and the management UI show shadow matches, agreement rate and cost; the shadow state counts against the agent budget only for decision or python cost
- [x] #5 memory.rule_stats (and the Inspect view) shows rule coverage over a period: the share of scheduled invocations answered by rules, so an agent can measure whether its rules help
- [x] #6 Tool descriptions, docs/design.md section 10 and docs/api.md describe the simulation loop (draft, backtest with coverage, template test, shadow, active); tests with fake HA and fake providers cover each part, including that shadow and simulation never write to HA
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation notes (task-42):
- Migration 1150 rebuilds rules with the state shadow. It copies rule_versions and rule_stats out and back with column lists, as 1131 did. The test checks the rows and PRAGMA foreign_key_check. It adds rule_shadow_runs, rule_backtests.answered and rule_backtest_cases.seen.
- Backtest coverage: considered = the candidates that the backtest tested; answered = matched cases with a rule result; coverage = matched / considered. The first 10 no_match cases keep 'seen': source, inputs, data, context (empty at the match step) and the states of the entity IDs that the match template names as constants (from the Jinja AST), read from the scoped view only. An out-of-scope entity shows as null. The tool summary gives 5 samples and a note when nothing matched.
- self.test_template renders through TemplateEngine with the scoped view. It never calls the tool executor, so it runs no python or decision action and collects no live context. A past invocation uses the recorded input states, data, context of the rule and agent_result; now() is the invocation time. Limits: template 10,000 characters, render time of the rule templates, 4,000 characters of text in the answer. authorize checks the owner of the rule and of the invocation.
- Shadow ordering decision: the rule stage tests active rules only. Shadow rules never stop or change that search. A shadow rule runs only when no active rule answered and an ok agent turn answered (not a dry run, not a failed turn). Every matching shadow rule runs, up to 10 per invocation. A run with no match writes no row. The stage keeps a copy of the scoped states (at most 64 pending invocations), so the run sees the states at the start of the turn.
- Shadow runs use DryRunEvaluator: no writes, no audit row, no live statistics, no result cache. Each run has its own current_invocation, so decision cost is exact and counts towards the agent budget. The budget pre-check covers decision and python actions; template runs skip it (they cost nothing). An action_response context item without a recorded value gives skipped.
- Coverage reading of 'scheduled invocations': every invocation that ran, is not a dry run, and has a source that a rule can answer (not review, assist, chat, test). by_source shows the schedule source on its own. The lead may want a narrower definition.
- The user can set shadow from each state in the API (no effect on the house). The draft -> active refusal stays. The manage tools still enable (active) or disable (off) a rule; they do not set shadow.
- self.update returns a shadow rule to draft (new version). The self.create and self.set_rule_state descriptions and design 10.9 say so.

Validation: mise run check passed after git merge impl2 (lint ok, 1803 app tests passed and 5 skipped, integration 43 + 10 passed, frontend 219 passed). Evidence per AC (app/tests/test_rule_simulation.py unless named):
- AC1: test_a_backtest_reports_coverage_and_why_cases_did_not_match, test_a_backtest_with_no_match_says_so, test_declined_cases_count_as_matched_not_answered; API backtest route asserted in test_the_api_sets_shadow_and_lists_shadow_runs_and_coverage.
- AC2: test_test_template_renders_against_the_current_states, _returns_the_error, _is_bounded, _replays_a_past_invocation, _refuses_another_agents_invocation; test_tool_executor.py out-of-scope CASES for self.test_template (rule and invocation of another agent, tool_off).
- AC3: test_a_shadow_rule_runs_next_to_the_turn_and_never_writes, test_a_python_shadow_run_never_writes (real bwrap sandbox, ran, not skipped), test_a_decision_shadow_run_counts_its_cost, test_shadow_rules_never_stop_the_search_for_an_active_rule, test_every_matching_shadow_rule_runs, test_a_shadow_rule_with_no_match_records_nothing, test_a_dry_run_starts_no_shadow_run, test_stop_cancels_running_shadow_runs.
- AC4: test_a_promoted_shadow_rule_answers, shadow figures in rule_stats and memory.rule_stats (first shadow test), test_a_spent_budget_stops_decision_shadow_runs, test_a_template_shadow_run_ignores_a_spent_budget; frontend Rules.test.tsx 'shows shadow figures, shadow runs and backtest coverage' and 'puts an active rule in shadow'; test_tool_executor.py CASES for self.set_rule_state.
- AC5: test_rule_stats_without_a_rule_reports_coverage; coverage route in the API test; frontend 'shows the rule coverage of the agent'.
- AC6: design 10.1, 10.4, 10.7 and new 10.9; docs/api.md (state route, backtest fields, shadow-runs and coverage routes; test_api_doc passes); tool descriptions; app/README.md. No-HA-write checks: commands_of('call_service') == [] in the shadow, python shadow, template test and foreign-invocation tests; migration test test_1150_keeps_rules_versions_and_stats_and_allows_shadow.

Review fixes (commit fd2145a), each with a test in app/tests/test_rule_simulation.py unless named:
- M1: records.purge deletes shadow runs older than the record cutoff (purge now returns three counts). insert_shadow_run caps rule_result, agent_result and writes at 4,000 characters and keeps the newest 500 rows of each rule version. delete_agent deletes the shadow runs of the agent. Test: test_shadow_runs_are_purged_capped_and_go_with_the_agent.
- M2: the match renders first. The budget check runs in the new after_match hook of DryRunEvaluator.evaluate, so only a matched case can record budget. A cancel before the match records nothing. Tests: test_a_spent_budget_records_nothing_without_a_match, test_a_cancel_before_the_match_records_nothing, test_stop_cancels_running_shadow_runs (now waits for the decision request).
- L1: design 10.7 and docs/api.md list the state changes: each state to shadow or off; shadow or off to active; draft to active by the agent only. No per-version tracking.
- L2: each run reads the rule again and skips it when it is no longer shadow or has a new current version. Test: test_a_rule_changed_during_the_turn_gets_no_shadow_run.
- L3: backtests, shadow runs and template tests render under the pool owner '<agent ID>:sim'. At most 2 python shadow runs run at a time (a semaphore in ShadowRunner). Test: test_shadow_renders_use_their_own_pool_owner.
- L4: set_state refuses an 11th shadow rule with too_many_shadow_rules (409 in the API). Tests: test_an_eleventh_shadow_rule_is_refused, and the API test.
- L5: manage.set_agent_item_enabled takes rule_state (active, shadow or off) for a rule; the change action is rule.shadow for shadow. AgentStateStores.set_rule_state publishes the rules event 'updated', for the self and manage paths. Tests: test_manage_changes.py::test_manage_sets_a_rule_to_shadow, test_the_self_tool_publishes_a_rule_change.
- N4: a template test with an invocation_id filters the recorded inputs through the current scope. Test: test_test_template_filters_recorded_inputs_by_the_scope.
- N1, N2, N3 and N5 of the review stay as they are, as the lead asked.
Validation: git merge impl2 (up to date), mise run check passed: lint ok, 1812 app tests passed and 5 skipped, integration 43 + 10 passed, frontend 219 passed.

Lead: independent review (review-42) found 0 high, 2 medium, 5 low, 5 notes; M1, M2, L1-L5 and N4 fixed (fd2145a). Upgrade check on a copy of the live 0.3.2-backup database (22807 rows, 1 rule with 3 versions and 3 backtests): migrations 1140 and 1150 applied, counts unchanged, rule state kept, fk and integrity ok. Lead re-ran mise run check after the fixes: app 1812 passed, 5 skipped; frontend 219; integration 43+10.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-22 14:44
---
Proposed follow-ups (not created): (1) retention for rule_shadow_runs: the purge loop does not touch it, and it gets one row for each matched invocation; (2) mention the shadow step in the default review prompt if it describes backtest then set_enabled; (3) a router-level test for a dry-run invocation with a shadow rule (the current test calls the hook directly); (4) let the manage tools set the shadow state; (5) confirm the reading of 'scheduled invocations' for coverage (now: every rule-eligible source, with by_source).
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added a rule simulation loop for agents (design 10.9). Backtests now report coverage (considered, matched, answered, declined, matched/considered) and keep what the match template saw for unmatched cases; self.backtest_rule returns up to 5 such samples. New self.test_template renders a rule template in the sandbox against the current states or one recorded invocation, with no writes and no tool calls, bounded in size and time. New rule state shadow (migration 1150): shadow rules run after an ok agent turn through the dry-run evaluator, never answer and never write, and record agreement and cost in rule_shadow_runs; self.set_rule_state sets active, shadow or off. memory.rule_stats without rule_id, a new coverage route and the Inspect Rules screen show rule coverage; rule statistics and the UI show shadow matches, agreement and cost. Verified with mise run check after merging impl2 (1803 app tests, 219 frontend tests passed). Left In Progress for lead review.
<!-- SECTION:FINAL_SUMMARY:END -->
