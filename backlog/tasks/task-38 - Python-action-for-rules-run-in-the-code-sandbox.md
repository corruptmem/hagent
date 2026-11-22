---
id: TASK-38
title: 'Python action for rules, run in the code sandbox'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 10:42'
updated_date: '2026-11-22 11:37'
labels:
  - feature
dependencies: []
priority: medium
ordinal: 41000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A rule action can only be a template (Jinja) or a decision request (design section 10). Numeric control logic is awkward in Jinja: per-room trim steps, interpolation between learned operating points, a fit over history. Add a third action type, python. The runtime runs the agent-written script in the code sandbox (design section 19.1, task-36). Input: one JSON document on stdin with the invocation source, input values, caller data, collected context and the current time. Output: one JSON document on stdout. The result template receives it as the action output, and the existing writes and result steps stay unchanged. The script never talks to HA (the sandbox has no network). Rules stay pure functions, so backtests and trials work as before. This serves any agent, not only heating.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A rule spec accepts an action of type python with the script text and optional limits; the self tools and the rules API validate it, and docs/design.md section 10 and docs/api.md describe it
- [x] #2 The runtime runs the script in the sandbox with the rule context as JSON on stdin, and passes the parsed stdout JSON to the result template as the action output
- [x] #3 A script that times out, exits non-zero, prints invalid JSON or exceeds the output limit makes the rule decline, with the reason in the rule statistics and the invocation trace
- [x] #4 When the sandbox is not available, or the agent definition does not turn on tools.sandbox, a python rule declines and the agent cannot create one (clear error)
- [x] #5 Backtests and trials run python rules against recorded history with the same input document, and write nothing
- [x] #6 Tests (no live HA, no provider) cover the happy path, each failure mode, scope checks of writes, and backtest; tests that need root skip without it
- [x] #7 The management UI shows the script of a python rule version read-only
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Spec: add PythonAction (type python, script, optional limits that only lower the sandbox limits) to rules/spec.py.
2. Sandbox: add stdin support to launcher.run (pipe, written by a task). Add Sandbox.run_scratch: a fresh empty folder per run under the data folder, owned by the agent's sandbox UID, with a small quota; deleted after the run; leftovers removed at start. The agent workspace is not visible to a rule run.
3. rules/python.py: build the input document (source, inputs, data, context, now), run the script, parse stdout as one JSON document; every failure raises a decline with a reason.
4. Rule stage: python branch; declines record a reason (rule_stats.last_decline, invocations.rule_detail, migration 1130).
5. Backtest evaluator: python branch with now = past invocation time; no writes.
6. checks.py: python action needs tools.sandbox and an available sandbox (clear error codes).
7. Docs: design 10.1, 10.4, new 10.8, api.md, app README; self tool description.
8. Frontend: show the script of a python rule version read-only.
9. Tests: happy path, each failure mode, write scope check, backtest, availability; frontend test.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation (task-38):
- Spec: PythonAction (type python, script up to 100,000 characters, optional limits wall_seconds, cpu_seconds, memory_mb, output_kb). rules/python.py builds the input document, runs the script and parses stdout. The rule stage and the backtest evaluator share it.
- Launcher: stdin goes through a pipe. A separate task writes it while the readers run, so a large input cannot block. A closed pipe is not an error. A temp file as stdin was rejected: it would give the code a writable host file outside the quota.
- Folder decision: a rule run uses a new empty scratch folder (data folder/sandbox-rules/<agent>-<random>), not the agent workspace. Reasons: a rule stays a pure function of its input document, so backtests replay it exactly; a rule never changes the workspace; a rule never waits for the workspace lock. The folder belongs to the agent's outer UID (same isolation; bwrap binds only the scratch folder). Cost: a rule run and a sandbox.run of the same agent share RLIMIT_NPROC. Quota 16 MiB and 100 entries. The service deletes the folder after the run (no symlink is followed) and deletes left-over folders at start.
- Conservative choices: time limits default to 10 s for rules (sandbox default is 60 s); spec limits can only lower the sandbox limits; rule runs do not count towards runs_per_turn and write no audit row (they are not tool calls); input cap 1 MiB; output cap is the output_kb limit; stdout is decoded with U+FFFD replacement for invalid UTF-8 (harmless, the text still parses or fails as JSON); NaN, Infinity and out-of-range floats fail.
- Every script failure (sandbox off or unavailable, start error, limit, exit code, output limit, invalid JSON) makes the rule decline. Migration 1130 adds rule_stats.last_decline/last_decline_at and invocations.rule_detail. The decline reason is generic: it applies to every action type. The trace returns invocation.rule_detail.
- Reading of AC1 'rules API validates it': no rule route accepts a spec. The routes validate stored specs with RuleSpec (422 invalid_rule), and the self tools and manage.create/update_agent_item validate new specs (check_rule_spec). Both are tested for python specs.
- python -m hagent_app.sandbox now also runs one scratch rule run with stdin; the smoke script prints it.

Verification:
- AC1: test_the_spec_accepts_a_python_action_with_limits, test_the_spec_rejects_a_bad_python_action, test_the_agent_cannot_create_a_python_rule_without_the_sandbox (self tools), test_the_rule_routes_validate_python_specs (routes: read, backtest, 422 invalid_rule). Docs: design 10.1, 10.4, 10.7, new 10.8, 19.1; api.md Rules, Code sandbox, invocation list and trace; app README 'Python action'.
- AC2: test_a_python_rule_answers_from_the_script_output (stdin document, result template, write), test_a_script_runs_in_an_empty_scratch_folder, large input tests. Production path: mise run smoke-app passed with the hagent AppArmor profile loaded, mode isolated_uid (root, setpriv): 'PASS scratch run of a rule script: {"sum": 6, "uid": 1000, "cwd": "/workspace", "files": ["x.txt"]}'.
- AC3: test_a_failing_script_makes_the_rule_decline (wall time busy loop, wall time sleep, exit code 3, exception, invalid JSON, output limit, NaN) asserts reason 'declined', the reason in outcome.detail, rule_stats.last_decline, and no HA call; test_a_declined_python_rule_shows_the_reason_in_the_trace asserts invocation_trace().invocation.rule_detail.
- AC4: test_the_agent_cannot_create_a_python_rule_without_the_sandbox (sandbox_off, sandbox_unavailable), test_a_python_rule_declines_when_the_sandbox_goes_away (probe unavailable, tools.sandbox turned off; no run starts).
- AC5: test_a_backtest_runs_a_python_rule_on_recorded_history (recorded inputs, writes recorded not sent, live stats 0, declined case with reason), test_a_python_backtest_gets_the_time_of_the_past_invocation, test_a_backtest_gives_the_script_the_live_input_document (equal documents except now), test_a_trial_of_a_python_rule_writes_nothing_and_compares.
- AC6: the tests above run with fake HA and no provider; real bwrap tests skip with the probe reason when bwrap cannot run; test_output_feeds_writes_that_are_checked_again proves an out-of-scope value from the script never reaches HA (audit denied, out_of_scope).
- AC7: frontend Rules.test.tsx 'shows the script of a python rule version read-only' (a pre element, no text box) and Trace.test.tsx 'shows the decline reason and the script of a python rule'.
- mise run check passed after git merge impl2 (app 1718 passed, 5 skipped root/ext4 tests that existed before; frontend 211 passed; integration 43 + 10 passed).

Security review fixes (review38):
- M1: settings rule_backtest_cases (default 50, 1-1000) and rule_backtest_seconds (default 120, 10-3600), with help text. A python rule backtest uses the case setting as its default limit, and asyncio.timeout over the whole case loop; at the budget it ends with status time_limit (migration 1131 rebuilds rule_backtests with the new status and keeps the cases). Scratch runs of backtests do not count towards runs_per_turn; the two settings bound them instead (documented in runner.py, design 10.8, api.md). Tests: test_m1_a_python_backtest_has_a_low_default_case_limit, test_m1_a_python_backtest_stops_at_its_time_budget, test_m1_template_backtests_have_no_time_budget, test_m1_the_backtest_limits_are_settings_with_bounds, test_1131_keeps_backtests_and_cases_and_allows_time_limit, Settings.test.tsx 'saves the limits of python rule backtests'.
- L1: the launcher waits up to 2 s (shielded) for the killed chain on cancel; run_scratch removes its folder shielded and tries twice; the sandbox component removes scratch folders older than 1 h every 15 min. Tests: test_l1_a_cancelled_run_waits_and_removes_its_folder, test_l1_the_timer_removes_only_old_scratch_folders, test_l1_the_component_sweeps_scratch_folders_on_a_timer.
- L2: in same-UID mode a failed removal gives owner rwx back to each folder (no symlink followed, depth bound) and tries again. Test: test_l2_a_locked_folder_does_not_stay_in_same_uid_mode.
- N1: one scratch run at a time per agent (asyncio.Lock per agent). Test: test_n1_scratch_runs_of_one_agent_do_not_overlap.
- N2: rule_detail is redacted in the invocation list and trace queries, last_decline in rule statistics. Test: test_n2_decline_reasons_are_redacted.
- N3: an unexpected rule or backtest-case error stores 'internal error (<type>); the app log has the detail'. Test: test_n3_an_unexpected_error_stores_a_generic_text.
- N4: Sandbox.run has no count parameter; run and run_scratch call a private _run. Test: test_n4_scratch_runs_never_count_and_run_takes_no_count.
- N5: the input document accepts JSON types plus datetime, date and finite Decimal only. Test: test_n5_the_input_document_accepts_only_known_types.
- mise run check passed after git merge impl2 (app 1732 passed, 5 skipped root/ext4; frontend 212; integration 43 + 10). mise run smoke-app passed (AppArmor profile loaded, isolated_uid, scratch run PASS).

Lead: independent security review (review-38) found 0 high, 1 medium (M1), 2 low (L1, L2), 5 notes; all fixed by the author (495be31, a7b92d1, b314d2f) and verified by the reviewer, including migration 1131 data preservation and the root sweeper. Lead fixed the two follow-up notes NEW-1 and NEW-2 with a test. Upgrade check on a copy of the live 0.3.0 database (15291 rows, 24 tables): migrations 1130 and 1131 applied, row counts unchanged, foreign_key_check empty, integrity ok. mise run check: app 1733 passed, 5 skipped; frontend 212; integration 43+10.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-22 11:08
---
Proposed follow-ups (not created): 1) Live HA OS check: activate a python rule on the live install and confirm a run and a decline in the trace (needs the live system, outside this task). 2) Consider a per-agent cap on concurrent rule script runs, because rule runs and sandbox.run share RLIMIT_NPROC of the agent UID. 3) Consider letting a rule read selected workspace files read-only as a context item, if agents need learned data that is too large for a store file.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Rules gain a python action that runs the agent-written script in the code sandbox, in a fresh scratch folder per run, with JSON on stdin and stdout. Any failure declines with a redacted reason in rule statistics and the trace. Python rules need a working sandbox and tools.sandbox. Backtests replay scripts with recorded inputs, are bounded by rule_backtest_cases and rule_backtest_seconds, and never send writes. The UI shows the script read-only. Security-reviewed; all findings fixed.
<!-- SECTION:FINAL_SUMMARY:END -->
