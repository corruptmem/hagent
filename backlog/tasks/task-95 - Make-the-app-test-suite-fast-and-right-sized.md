---
id: TASK-95
title: Make the app test suite fast and right-sized
status: Done
assignee:
  - '@builder-task95'
created_date: '2026-12-01 20:04'
updated_date: '2026-12-01 22:09'
labels: []
dependencies: []
priority: high
type: chore
ordinal: 138000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app test suite has about 4,200 tests in 140 files (about 76,000 lines, against about 95,000 lines of app source). A full run takes about 10 minutes in one process. Parallel feature branches queue behind it. Goal: a full run in a few minutes, and a suite that has no redundant or low-value tests.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A report (in the task notes) gives the 30 slowest tests and files with --durations, and the cause of each slow group (real sleeps, wall-time waits, subprocess, git, uv, DB setup)
- [x] #2 A report evaluates the size: duplicated or overlapping tests, over-parametrised cases, tests that only repeat another test, tests of removed features; with a count and a recommendation per group
- [x] #3 No test is deleted without the lead's approval of the list in the report
- [x] #4 The suite runs in parallel (pytest-xdist or equivalent) where safe, with per-worker temp folders and no shared state; mise run check uses it
- [x] #5 Slow fixtures and real sleeps are fixed where a fake clock or shared fixture works
- [x] #6 The full app suite time before and after is in the notes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Measure a serial baseline in /dev/shm with --durations and JUnit XML per-file times. Record the load and the temp space.
2. Find the cause of each slow group. Fix real sleeps, subprocess fan-outs and slow fixtures where a shared fixture or a fork works.
3. Add pytest-xdist (3.8.0, July 2025). mise run test runs 4 workers with worksteal. Check that collection order is stable and that no test shares state.
4. Evaluate the size of the suite. Write the groups, counts and recommendations in the notes. Delete nothing before the lead approves the list.
5. Measure the full suite again, serial and parallel, in /dev/shm.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
## Measurements (AC1, AC6)

All runs used the slot script with TMPDIR and --basetemp in /dev/shm, on a host with 6 cores. Other builders ran tests at the same time. Load is the 1-minute load average, sampled every 15 to 30 s.

| Run | Commit | Wall time | Load min-max (avg) | Temp space at end |
|---|---|---|---|---|
| Before, serial | 9e4ff2d | 687 s | 2.9-11.8 (5.9) | 2,353 MB |
| After, serial (-n 0) | 8ef480c | 416 s | 2.9-7.3 (4.2) | 2,353 MB |
| After, parallel (-n 4, worksteal) | 8ef480c | 114 s | 4.1-5.7 (4.7) | 2,377 MB |
| After, `mise run test` on the merge with impl2 | 1214b6e | 113 s | 1.5-4.6 (3.5) | 2,398 MB |

- The "before" run had 2 setup errors (sqlite "disk I/O error": the /dev/shm quota) and 1 failure (test_a_chain_of_more_than_256_calls_works passed its 60 s wall time under load). All "after" runs passed: 4,195 passed and 11 skipped before the merge, 4,243 passed and 11 skipped after the merge with impl2 (4,254 collected).
- A run on the main disk (97 % full) ran at less than half the speed. Do not compare on-disk times with /dev/shm times.
- A full run keeps every tmp_path folder: about 2.4 GB for each run, serial or parallel. Size each parallel slot for 2.5 GB.

### Where the time went (before, serial, from JUnit XML)

- The 30 slowest tests took 317 s of 682 s (46 %). The 10 slowest took 253 s.
- 3,388 tests ran in less than 0.1 s each. Together they took 116 s (17 %).
- Database migrations: 2,697 new test databases, 41 ms each (54 migrations). That was 111 s of worker time (21 %).

### The 30 slowest tests, with the cause

| Time | Test | Cause | Action |
|---|---|---|---|
| 60.4 s | test_pydantic_ai_private::test_no_other_private_import | A regex with nested quantifiers backtracked on the app source. | impl2 (TASK-90) fixed it with ast. Now 0.7 s. |
| 60.1 s | test_code_cli::test_a_chain_of_more_than_256_calls_works | 300 hagent CLI processes, each a new interpreter (subprocess). | One interpreter forks 300 children. A forked child gets its own stream. Now 0.8 s. |
| 43.8 s | test_code_memory::test_a_long_turn_fits_in_the_default_tool_call_limit | 335 model steps. pydantic_ai_harness step persistence reads and deep-copies all earlier events at each step (quadratic). | None. See proposal P4. |
| 30.0 s | test_tool_executor (1 setup) | /dev/shm quota ("disk I/O error"), then a wait. | Environment. Not in the "after" runs. |
| 14.3 s | test_import_cycles::test_each_module_imports_alone | 44 new interpreters (subprocess), each loads all third-party packages again. | One interpreter loads the third-party modules, then forks a child for each app module. Now 5-6 s, with about 15 % of the CPU. A new test proves that the check finds an order-hidden cycle. |
| 13.3 s, 5.5 s | test_code_compaction (2 tests) | Long turns, the same step persistence cost as above. | None. See P4. |
| 13.0 s | test_sandbox::test_wall_time_limit_stops_the_run_and_every_process | A fixed wait to 13 s (real sleep). | A child writes a heartbeat file. The test checks that the file stops growing. Now 1.5 s. |
| 6.1 s x 4 | test_providers_streaming (read and request timeouts) | Wall-time waits for real HTTP timeouts of 5 and 6 s. | None. The file header sets 5 s as the margin for a timeout that must not fire. They use no CPU, so under xdist they only hold a worker. See P5. |
| 5.6 s | test_code_cli::test_processes_above_the_open_cap_wait_for_a_place | 12 Python processes (subprocess) with a 2 s sleep. | None. |
| 5.1 s | test_code_repack::test_due_after_the_commit_count | 200 git commits (subprocess; REPACK_COMMITS = 100) and a repack. | None. |
| 5.1 s, 2.3 s | test_rule_render_pool (2 tests) | Real wall-time limits: the greedy renders hold their workers for 2 s by design; the second test waits for a kill. | None. |
| 4.9 s | test_code_calls::test_replies_that_the_worker_does_not_read_stop_it | A sandbox worker (subprocess) whose pipe fills up to the reply buffer cap. | None. |
| 3.2 s | test_backtest::test_backtest_renders_have_the_worker_limits | Real wall time: two template renders killed after the 1 s limit plus grace. | None. |
| 2.6 s, 2.0 s | test_main (2 tests) | The app as a subprocess (`python -m hagent_app`): interpreter start, imports and a reconnect. | None. |
| 2.3 s, 2.0 s, 1.7 s | test_code_wakes (3 tests) | DB and rig setup (1.7 s and 1.2 s of the times are setup) and 1,000 invocations. | The template database cuts the setup. |
| 2.1 s | test_approvals::test_review_l4_answer_after_expires_at_is_late | A real 2 s approval timeout (timeout_seconds=2). A patched clock makes the answer late. | timeout_seconds=0.5, as the other approval tests use. Now 0.56 s. |
| 1.9 s | test_json_schema::test_the_step_budget_stops_a_branching_chain | CPU: a branching schema chain until the step budget stops it. | None. |
| 1.8 s, 1.6 s, 1.6 s | test_code_runtime (3 tests) | Sandbox workers (subprocess) with CPU limits of 1 s, a fake prlimit that sleeps, and the quota guard. | None. |
| 1.7 s | test_collapse::test_collapse_cuts_the_sent_tokens_of_a_long_turn[80] | A long turn of 80 steps, run twice (collapse off and on). | None. |
| 1.7 s | test_skills::test_deep_yaml_fails_cleanly | CPU: YAML with 3,500 nested brackets. | None. |
| 1.6 s | test_non_finite::test_no_route_calls_web_json_response | Parses all app source files with ast. | None. |
| 1.5 s | test_code_brain::test_the_history_is_in_the_tree_and_a_restart_continues | A turn, its history in git (subprocess), and a second turn after a new runner. | None. |

By file (before, serial): test_code_cli 78 s, test_pydantic_ai_private 60 s, test_tool_executor 48 s, test_code_memory 45 s, test_code_conversation 32 s, test_providers_streaming 31 s, test_sandbox 19 s, test_code_compaction 19 s, test_code_runtime 17 s, test_code_files 17 s, test_code_calls 16 s, test_import_cycles 14 s.

## Speed changes (AC4, AC5)

- pytest-xdist 3.8.0 (released 2025-07-01) and execnet 2.1.2 (2025-11-12) are new dev dependencies.
- `mise run test` runs `uv run pytest -n ${HAGENT_TEST_WORKERS:-4} --dist worksteal`. HAGENT_TEST_WORKERS=0 runs in one process. A plain `uv run pytest` stays serial, so a run of one file starts no workers.
- xdist gives each worker its own folder under --basetemp (popen-gw0 to gw3). The collection order is the same with each PYTHONHASHSEED, so the workers agree. The one process-wide cache in the helpers (the client site copy, helpers/code.py) is per process and uses mkdtemp. No test uses a fixed port or a fixed temp path.
- conftest.py: a session fixture replaces `database.migrate` (the name that Database.open calls). A new, empty database gets a copy of a migrated in-memory template (SQLite backup API). Then the real migrate runs and applies nothing. A database with any table runs the real migrations. test_migrations.py and test_migration_*.py call migrate directly. test_database_open_runs_migrations uses the real migrate.
- test_code_cli_channel: the `_call` helper read no reply when the app sent channel_busy and closed the stream before the test wrote its frame (BrokenPipeError). This race showed once under xdist load. The helper now reads the reply after a broken pipe, as hagent._socket does.
- test_approvals::test_review_l4_answer_after_expires_at_is_late: the approval timeout is 0.5 s, not 2 s. A real expiry before the answer also gives `late`.
- AC5 is partly open: the 4 streaming timeout tests (P5) and the long-turn tests (P4) still wait on real time or do real work. They need the lead's decision.
- Per-test time of the scope matrix after the changes: test_tool_executor 281 cases 44.8 s to 4.5 s.

## Size evaluation (AC2)

The suite has 4,198 tests in 143 files (4,205 after the merge of impl2 and the new tests here). The size is not the main cause of the run time. After the changes, the 3,388 fast tests and the parametrised matrices cost less than 30 s of worker time in all. A deletion of all candidates below saves less than 5 s of wall time at 4 workers. So the recommendations below are for maintenance cost, not for speed.

| Group | Count | Cost after (worker time) | Recommendation |
|---|---|---|---|
| G1. Scope matrix of the executor: test_tool_executor::test_out_of_scope_call_never_reaches_ha_or_a_store | 281 | 4.5 s | Keep. AGENTS.md requires an out-of-scope test for each tool. |
| G2. The code-origin replay: test_code_calls::test_an_out_of_scope_call_from_code_never_reaches_ha_or_a_store | 97 | 1.5 s | Keep. It checks the code origin and the audit row for each code tool. |
| G3. Replays of G2 through other wrappers: test_code_conversation::test_an_out_of_scope_call_of_the_conversation_never_reaches_ha_or_a_store (97) and test_code_shadow::test_an_out_of_scope_call_in_shadow_mode_is_refused (97) | 194 | 4.2 s | Merge (proposal P1): one case for each of the 23 error codes in each file, about 46 cases in place of 194. The same ToolExecutor check runs under each wrapper. |
| G4. Validation tables: test_agent_definition::test_invalid_definitions (67), test_code_agent_toml::test_a_bad_file_names_the_location_and_the_reason (41), test_rule_templates_ha::test_the_sandbox_matches_ha (71), test_sub_agents::test_a_wider_sub_agent_core_is_refused (29), test_outputs::test_a_bad_spec_fails (20), test_settings::test_invalid_settings_are_refused (17) | 245 | 0.3 s | Keep. Each case is a distinct input rule. They cost almost nothing. |
| G5. Removed features: tests of the private store of a code agent from before TASK-66.17 (helpers/legacy.py, in 6 files) and the output_file_retired cases (4 in each scope matrix) | about 25 | less than 1 s | Keep while live code agents can still have a private store. Delete them with the migration that removes those stores. |
| G6. Long-turn tests: test_code_memory (1 test, 44 s) and test_code_compaction (2 tests, 18 s) | 3 | 62 s | Proposal P4. These tests are the critical path of a parallel run. |
| G7. Migration tests: 15 test_migration_1NNN files | 26 | less than 1 s | Keep. Live databases still pass through these migrations. |

I found no test that only repeats another test line for line. The overlap is in G3: the same case list goes through three wrappers.

## Proposals for the lead (no test is deleted or merged yet, AC3)

- P1. Cut G3 to one case for each error code: test_code_conversation and test_code_shadow, 194 cases to about 46. Saves about 3 s of worker time and 148 collected items.
- P2. Keep G1, G2, G4, G5 and G7 as they are.
- P3. Delete G5 only with the migration that drops the private stores of code agents (a separate task).
- P4. test_code_memory::test_a_long_turn_fits_in_the_default_tool_call_limit: cut the turn from 335 calls to about 60 calls (3 times the old limit of 20). It stays above the old limit. The time goes from 44 s to about 3 s (an estimate), because the step persistence cost grows with the square of the steps. A parallel run then ends near 100 s. Also report the quadratic cost of pydantic_ai_harness step persistence: a long production turn pays it too. That is a separate task.
- P6. Sizing: 3 test slots with `-n 4` each make 12 workers on 6 cores. The lead can lower the default HAGENT_TEST_WORKERS or the slot count.
- P5. test_providers_streaming: the 4 timeout tests could use 2 s and 2.5 s in place of 5 s and 6 s. That saves 14 s of idle worker time. The file chose 5 s as the margin for a loaded host, so I left it.

## Lead decisions and result

- P1 done: test_code_conversation and test_code_shadow run one case for each error code (one_per_code in test_tool_executor.py). 194 cases became 46. A comment names test_tool_executor.py and test_code_calls.py as the place of the full set.
- P2: kept. P3: not in this task (the lead opens a follow-up). P5: kept as is (the lead's decision), so the 4 streaming timeout tests still wait on real time.
- P4 done: test_code_memory long turn makes 63 calls (48 step calls and 15 helper calls), 3 times the old limit of 20. It still runs with no tool call limit and asserts that the turn ends ok. 44 s became 2.6 s.
- P6 done: tmp_path_retention_policy = "failed" in pyproject.toml.

Final full run: `mise run test` (4 workers, worksteal) through the slot script, basetemp in /dev/shm, commit 11f512a's tree before commit. 4,095 passed, 11 skipped, 102 s wall. Load 1.8-6.0 (avg 3.8). Temp space: 49 MB at the peak (sampled every 5 s), 1 MB at the end. Before the policy: 2.4 GB.

Acceptance criteria: AC1, AC2 and AC6 from the report above. AC3: the lead approved P1 and P4 before the change, and no test was deleted outright. AC4: mise run test uses pytest-xdist; the full run above passed. AC5: real sleeps fixed in test_sandbox, test_approvals, test_code_cli, test_import_cycles and test_code_memory; P5 stays by the lead's decision.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Full app suite 687 s -> about 100-130 s: pytest-xdist (4 workers, HAGENT_TEST_WORKERS), a migrated template database per worker, fixes for the slowest tests (chain 60->0.8 s, import cycles 14->5 s, sandbox 13->1.5 s, long turn 44->2.6 s), and tmp_path_retention_policy=failed (2.4 GB -> 50 MB temp per run). Size evaluation: the count of tests is not the cost (30 slowest = 46 %, 3,388 tests under 0.1 s = 17 %); duplicated scope replays cut 194 -> 46 with the lead's approval; no test deleted outright. Follow-ups: TASK-97 (quadratic step cost in the harness), TASK-98 (old private store). Full check after merge: 4095 passed, 134 s.
<!-- SECTION:FINAL_SUMMARY:END -->
