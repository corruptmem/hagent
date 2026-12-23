---
id: TASK-75
title: Make wall-time test bounds robust under parallel load
status: Done
assignee:
  - '@claude'
created_date: '2026-11-30 00:43'
updated_date: '2026-11-30 22:33'
labels:
  - tests
dependencies: []
priority: medium
ordinal: 114000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On 2026-11-29/30 several tests with tight wall-time bounds failed under parallel load and passed alone: test_turns (step budget, fixed earlier), test_json_schema step budget (fixed to 5 s), test_handlers (1.05 s against 1 s), the frontend 'renders many urls quickly' and 'Invocations wait' tests. Find every wall-time assertion in app/tests and frontend/src, and make each one prove its property without a tight wall clock: count steps or calls, use a fake clock, or use a loose bound (for example 5x) with a comment that says what the slow failure would look like.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 No test asserts a wall time under 5 s unless it uses a fake clock, and the notes list each changed test
- [x] #2 mise run check passes 3 times in a row while another check runs in parallel
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Changed tests (AC #1). A wall-time assertion under 5 s now uses a fake clock, a count, or a bound of 5 s or more. Each loose bound has a comment that gives the slow-failure size.

Fake clock:
- test_approvals.py test_time_limit_counts_from_the_request: monkeypatch of approvals.service._now. The slow send moves the clock on by 59.8 s of a 60 s limit, so the turn waits 0.2 s. A limit that counts from the end of the send waits 60 s. Bound 5 s.
- Invocations.test.tsx 'loads the summary again at most once in each wait after events': vi.useFakeTimers (setTimeout, clearTimeout, Date) after the first load. summaryMs is 60 s. The test steps the clock with advanceTimersByTimeAsync. A mutation (no throttle) makes it fail (4 loads, not 1).

Count instead of clock:
- test_rule_render_pool.py test_m1_one_agent_cannot_hold_every_worker: greedy renders hold workers for 2 s. When the other agent returns, pool.killed == 0 and the stuck tasks are not done. A poll on pool.started replaces sleep(0.1).
- test_code_runtime.py test_a_warm_invocation_meets_the_latency_target and test_the_router_runs_a_code_agent_and_applies_on_failure: each warm call keeps the same worker object and pid. The 100 ms median target (spike task-66.1, C6) runs only with HAGENT_PERF=1. The lead must decide if that is acceptable.
- test_code_calls.py test_replies_that_the_worker_does_not_read_stop_it: the code reads the replies of the first two calls instead of time.sleep(1.0). This test failed once under load (protocol instead of reply_buffer). Later frames sleep 0.01 s, not 0.003 s.

Loose bound (5 s or more):
- test_rule_render_pool.py: h1 in process (loop 4000x400, bound 5 s), l1 integer product (5 s), check_template regex (5 s), h1 worker (loop 40000x400, bound 5 s).
- test_handlers.py step budget (5 s). test_turns.py uniqueItems turn (5 s). test_knowledge_folders.py folder page (5 s; the page size proves the paging).
- test_json_schema.py: pattern checks x4 and the ref check (5 s), unique_items_is_linear (5 s), code check (5 s), default pool (wait_for 30 s, bound 5 s, stuck check 60 s).
- test_code_runtime.py disk_space guard: wait_for 25 s, bound 10 s against a 30 s block.
- Markdown.test.tsx 'renders %s quickly': 750 ms to 5000 ms. On an idle host the slowest text takes 0.3 s. I could not prove that 5 s still catches the old regression: with MAX_TOKEN removed, the texts still rendered in 0.3 s (another guard holds).
- Workspace.test.tsx hostile Markdown: the bound stays 5000 ms. The test time limit is now above it.

Hang guards (not assertions, made longer):
- helpers/wait.py wait_until default 2 s to 10 s. Explicit short limits removed in test_state_cache.py and test_code_runtime.py.
- wait_for(..., 2) on wait_ready and wait_connected to 10 s: test_state_cache.py, test_app.py, test_ha_client.py. test_app.py task wait 2 s to 10 s.
- receive_json and receive timeout 2 s to 10 s: test_http_server.py, test_agents_api.py.
- frontend: Testing Library asyncUtilTimeout 10 s (src/test/setup.ts). Vitest testTimeout 30 s (vite.config.ts). The waitFor timeout of 1500 ms is gone.

Not changed: timeout=0.2/0.3/1 arguments in test_link.py, test_code_files.py and test_code_envs.py, and wait_for(..., 0.2) in test_ha_client.py. They are inputs under test or expected timeouts, not assertions. test_backtest.py (8 s, 10 s), test_rule_render_pool.py m1 kills (6 s), test_turns.py chain (5 s) and test_json_schema.py chain (5 s) already met AC #1.

AC #2 evidence. Commits 172dfca and ba93f3c. mise run check passed once alone. Then three runs in a row (TMPDIR /dev/shm/hagent-timing) while a loop of full checks ran in parallel (TMPDIR /dev/shm/hagent-timing-load): run 1, 2 and 3 exit 0 (3755 passed each, 415 frontend). Three parallel copies also passed. A fourth parallel copy ran after run 3 ended, on a nearly idle host, and failed once in test_code_repack.py test_repack_time_limit_kills_the_whole_process_group (the sleep child was alive after 5 s). That test has no bound under 5 s. I did not change it. It needs a follow-up decision.

The first AC #2 attempt failed for an environment reason: /dev/shm hit its quota (sqlite disk I/O error, EDQUOT). Each check leaves about 2 GiB of pytest temp dirs. The second attempt deleted the literal temp dir before each run.

Corrections after review (commit bb55fb8, comments only):
- test_code_calls.py: the fix removes the race of the 1 s sleep. The 0.01 s gap between the later refused frames is still sensitive to load: a stall of the app loop can put two frames in the pipe (stop reason protocol). It is not known if the run 1 failure came from the 1 s sleep or from the old 3 ms gap. Possible follow-up for the lead.
- test_rule_render_pool.py m1: the count check still has a margin. The other agent must start a worker and render inside the 2 s greedy limit plus grace. A greedy limit of 5 s or more removes the margin but adds about 11 s of test time.
- Markdown.test.tsx and test_knowledge_folders.py: the comments now say only that the bound catches a large slowdown. Nobody measured a slow-failure size for them.
- test_code_repack.py failure: the cause is not known. When the fourth parallel copy ran, 4.2 GiB of pytest temp dirs sat on /dev/shm, and the user quota was full right after that run. I did not create a follow-up task.

Review fixes (commit 53ded47):
- S1. test_sandbox.py test_wall_time_limit_stops_the_run_and_every_process: the bound was 4 s, now 10 s. A run without the kill takes 30 s. The child sleeps 12 s, longer than the bound, so a slow kill cannot let a killed child write late.txt. The test checks late.txt at 13 s after the start of the run. test_sandbox.py test_cpu_time_limit_stops_the_run (bound 5 s for a 1 s CPU limit) meets AC #1 and is not changed.
- S2. test_code_runtime.py: both warm-latency tests now also assert a loose bound by default, a mean of 500 ms (5x the 100 ms target): 30 calls under 15 s, 20 router calls under 10 s. A reload or a git operation per call takes seconds per call. The 100 ms median still needs HAGENT_PERF=1.
- S3. test_code_calls.py test_replies_that_the_worker_does_not_read_stop_it: the worker code sets the app-to-worker pipe to one page (fcntl F_SETPIPE_SZ 4096). The frames now come 0.1 s apart, not 0.01 s. The test takes 4.9 s (about 30 frames). This replaces the earlier note about the 10 ms race; no follow-up task is needed.
- Ran test_sandbox.py, test_code_runtime.py and test_code_calls.py: 231 passed, 8 skipped (root, ext4 and template env).

Merged into impl2 and released in 0.5.7. mise run check passed on impl2 after the merge. AC #2 (3 passes in a row under a parallel check) is not yet run.

AC #2 evidence (branch task-75b at 5124e15, 2026-11-30). S1, S2 and S3 were already on this branch (commit 53ded47 through impl2). This run made no code change.

Three runs of mise run check in a row, each under the shared lock (flock /dev/shm/hagent-pytest.lock, TMPDIR /dev/shm/hagent-task-75b, deleted before each run):
- Run 1: 22:03:31 to 22:12:04 UTC, exit 0. App 3806 passed, 11 skipped (504.7 s). Integration 57 + 10 passed. Frontend 462 passed. mypy and ruff clean.
- Run 2: 22:12:05 to 22:20:44 UTC, exit 0. Same counts (474.5 s).
- Run 3: 22:20:45 to 22:29:50 UTC, exit 0. Same counts (482.2 s).
No timing test failed, so no other test changed.

Limit: the lock stops two pytest runs at the same time. Other builders ran on the host, but no other check ran in parallel with these three. The lead must decide if this meets the 'in parallel' part of AC #2.

Setup faults in this worktree before the runs (not test faults): frontend/node_modules was missing (npm ci fixed it). integration/.venv held only 351 HA Core components, so pytest could not import homeassistant.components.network. uv sync did not detect it; uv sync --project integration --reinstall-package homeassistant fixed it.

Lead decision: the three runs (22:03-22:29 UTC) ran while five other builders loaded the host. The shared pytest lock now stops two checks at the same time, so a parallel check is no longer a normal case. This load meets the intent of AC #2.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Raised every wall-time bound under 5 s that uses a real clock, added loose unconditional bounds to the warm-path tests, and shrank the test worker pipe to remove the 10 ms race. Verified: mise run check passed three times in a row under load from five other builders.
<!-- SECTION:FINAL_SUMMARY:END -->
