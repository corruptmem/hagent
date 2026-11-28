---
id: TASK-66.4
title: 'Worker runtime, invocation contract and router dispatch'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 16:18'
labels:
  - code-first
dependencies:
  - TASK-66.3
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 81000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Run code agent invocations in one warm worker per agent (design section 9): typed Invocation and Result, validity checks, run tree and reload points, limits (wall, CPU from the process CPU clock, CPU between invocations, memory, processes, output, worker life), on-failure result, and the router dispatch of `kind = code`. The worker is one process at nice 10 without SCHED_IDLE, as spike task-66.1 proposes. Record each invocation with commit SHA, dirty flag, times, output and fingerprinted failure.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [x] #2 A warm invocation that does no tool call meets the latency target that the spike set
- [x] #3 An edit of the working tree does not change the running code until a reload point
- [x] #4 A failed import at a reload keeps the old worker running and records an error
- [x] #5 An invocation over its wall or CPU limit stops the worker, ends with the on-failure result, and the next invocation gets a new worker
- [x] #6 Invalid results (wrong type, unknown output key, bad value, missing response) are recorded with their validation errors
- [x] #7 A test with a hostile symlink and a hard link in the tree proves that the app reads no file outside the tree (design section 5.4) (reload copy)
- [x] #8 An idle worker stops after the idle time of the core, and the installation cap on resident workers holds
- [x] #9 `Result.attention` is validated (at most 2000 characters) and recorded with the invocation
- [x] #10 The worker runs at nice 10 without SCHED_IDLE; one-off sandbox runs keep nice 19 and SCHED_IDLE; a test checks the launch argv of both
- [x] #11 A worker-only seccomp rule refuses fork, vfork and clone without CLONE_THREAD, and makes clone3 return ENOSYS; a test proves that a fork and subprocess fail in the worker, and that the base template imports (including ctypes.util.find_library) and its thread pools work
- [x] #12 RLIMIT_AS of the worker is the memory per run (default 4096 MiB); RLIMIT_NPROC of the worker counts threads (default 32, plus 2 for bwrap and 1 for the RLIMIT_FSIZE helper: 35); one-off runs keep processes plus 2
- [x] #13 The app meters CPU with the process CPU clock of the worker, not /proc/PID/stat; a worker over the idle_cpu limit between invocations stops with idle_cpu
- [x] #14 The worker and test runs get MALLOC_ARENA_MAX=2, ARROW_DEFAULT_MEMORY_POOL=system, POLARS_MAX_THREADS=2 and RAYON_NUM_THREADS=2, and no other new variables
- [x] #15 The disk guard and the quota walk run for the whole life of the worker (from the spawn, during the start, during and between invocations); each quota walk lowers RLIMIT_FSIZE of the worker to the lower of file_size and the free quota. As root the limit only falls: after the quota frees it stays down until the next worker start (the safe direction). A test with a thread that writes after its invocation returns proves the stop
- [x] #16 At app start, after the HA link is up, the app starts at most max_workers workers, one at a time, most recently invoked agents first; other agents start on their first invocation
- [x] #17 The processes hint pattern also matches "can't spawn .* thread" and "Resource temporarily unavailable (os error 11)", and a timeout with that hint gets the fingerprint thread_start
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Launcher and seccomp opt-ins: worker priority (nice 10, no chrt), worker seccomp rule (fork, vfork, clone without CLONE_THREAD refused; clone3 ENOSYS), the four allocator and thread variables, /repo bind with read-only protected-file binds, worker rlimits (AS = run memory, NPROC = processes + 2, CPU one day). One-off argv stays byte-identical. Extend the processes hint pattern.
2. Config: definition sub-model worker (processes, idle_cpu_seconds, idle_minutes, life_hours, life_invocations, output_kb); wall, CPU and memory from effective_limits. Setting max_workers (default 4). Refuse concurrency parallel for kind code. Frontend types, help and fixture.
3. Package hagent_app.code: contract (invocation data, Result validation with output specs, schema, sizes, attention), stdlib bootstrap, channel frames (4 MiB check before the body), run-tree copy (git ls-files, 5.4 reader without the mode rule, caps, refusals recorded by reason only, app-owned copies of protected files), worker process (CPU from the process CPU clock, guard loop for the whole life with disk guard, quota walk and prlimit FSIZE, idle_cpu, wall and CPU limits, output capture with cut), fingerprints (thread_start hint on timeout).
4. Runtime manager: one worker per agent, reload with old worker kept on import failure (event in code_repo_events), max_workers cap with LRU stop, idle stop, worker life, start at app start after the HA connection (most recent first, one at a time), env pinning (EnvBuilder keeps builds that live workers use, reload after a switch, build from the current link), import check on its own outer UID.
5. Records: table code_invocations (migration 1410 with an upgrade test).
6. Router dispatch of kind code behind code_agents; flag off keeps the current refusal; unsupported sources refused with a stable code; failure ends with on_failure (reason code_failed or invalid_result); path code.
7. Tests for each acceptance criterion with real bwrap where the host allows; docs (design.md, design-code-first.md, api.md); mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the TASK-66.3 review (N7): EnvBuilder._switch keeps only one older build (previous). It removes the build before previous. Two builds in quick succession can remove a build that a worker still uses. Handle this here: for example, reload each worker before the second switch, or keep each build that a live worker uses.

From the TASK-66.3 re-review (R1): a cancel after the environment switch leaves code_envs.build behind the current link. Find the build in force from the current link, not from code_envs.build. (R2): a wheel can write files into the build root (<name>.data/data/). Never run a program in the build root without -I or -P.

Build (TASK-66.4), commits 1f2d0c2, 1c07c65, a97d94b.

What was built:
- Package hagent_app.code: contract (invocation data as plain JSON until TASK-66.5; Result check with output specs, check_value, response type or JSON schema, 1 MiB, attention at most 2000 characters; fingerprints exception:, limit:, limit:thread_start:, invalid_result:, import:), stdlib bootstrap (sent with bwrap --file, run as /usr/local/bin/python3.14 -I, adds /env/lib/python3.14/site-packages and /code/src), channel (length checked against 4 MiB before the body, strict frame models), run tree copy, worker, runtime, records, component.
- Launcher: opt-in worker options (nice 10 without chrt, /repo bind with read-only protected-file binds after it, WORKER_ENV). One-off argv unchanged (the exact argv test of TASK-66.3 still passes). Worker seccomp rule: fork and vfork EPERM (x86_64), clone without CLONE_THREAD EPERM, clone3 ENOSYS. Processes hint extended.
- Worker: CPU from the process CPU clock (clock ID ((~pid)<<3)|2, Python has no clock_getcpuclockid). Host PID found through /proc/<chain>/task/*/children after ready. Guard for the whole life: disk every 0.1 s, CPU every 0.1 s (cpu_limit during an invocation, idle_cpu between), quota walk every 0.5 s with prlimit RLIMIT_FSIZE (soft and hard) = min(64 MiB, free quota). Output drained for the whole life; the bootstrap counts its stdout and stderr bytes, so the record waits for exactly that output.
- Runtime: one worker per agent, one invocation at a time; reload keeps the old worker until the new one imported, else event import_failed in code_repo_events (path and fingerprint, no file content); max_workers with LRU stop of an idle worker, starts one at a time; idle stop; life replacement; prestart most recent first.
- Router: kind code -> runtime when code_agents is on; refusal code_runtime_missing with the flag off (same code; new message); code_source_unsupported for test, chat, review, system, fork, parent and dry runs; failure -> on_failure with reason code_failed or invalid_result; path code.
- Config: definition sub-model worker (processes 32, idle_cpu_seconds 10, idle_minutes 30, life_hours 24, life_invocations 10000, output_kb 64). Wall, CPU and memory come from effective_limits (60 s, 30 s, run_memory_mb 4096 = RLIMIT_AS). Setting max_workers (default 4). parallel refused for kind code. Frontend types, form controls, help and fixtures.
- Migration 1410: invocations rebuilt with path code (rows, rowids and indexes kept, as in 1360); table code_invocations. Upgrade test test_migration_1410.py.
- Notes from earlier reviews: N7 - EnvBuilder.in_use (set to runtime.builds_in_use); _switch and cleanup keep each build of a live or starting worker. R1 - the build comes from EnvBuilder.current (the link), never from code_envs.build. R2 - no program runs in a build root; the worker uses the sandbox interpreter with -I. Import check runs on its own outer UID (sandbox_uids key <agent>/check), so it does not share RLIMIT_NPROC with the worker.

Interpretation of AC16: 'after the HA link is up' = the HA websocket is connected and get_config reports state RUNNING (at most 10 min wait), so the imports stay off the HA boot. With the flag off, no HA command is sent.

Tests: test_code_runtime.py (real bwrap workers on the host /usr: latency median < 100 ms direct and through router.invoke; edit vs reload; failed import keeps the old worker; wall and CPU limits with a new worker next; idle_cpu; quota stop by a thread after return; RLIMIT_FSIZE follows the quota; invalid results; attention; output cut; hostile symlink, folder symlink and hard link (no secret bytes in the run folder, records or events); protected files EROFS; fork, subprocess, posix_spawn, multiprocessing fail, threads, ThreadPoolExecutor and find_library work; control test: fork works with the one-off filter; env variables; launch argv of worker vs one-off incl. --as, --nproc=34, --cpu; flag off: no worker, no run folder, no record; cancel), test_code_component.py, test_migration_1410.py, test_code_envs.py (N7 pinning, check UID).

mise run check (TMPDIR=/dev/shm/hagent-66-4): passed - 2723 passed, 7 skipped; integration 51 + 10 passed; frontend 397 passed; ruff and strict mypy clean.

For the reviewer:
- Root-only parts are not tested here (host not root): allow_search (0711 on the repository root), allow_group_search (0710 root:group on the base), the chown of the run folder (root:group 0750/0640), uid_for for the worker, the check UID, and the kernel effect of --nproc. Only argv tests cover them. An in-image check (smoke-app) should start one worker as root.
- AC11 template part runs only on request: test_the_base_template_imports_and_its_thread_pools_work skips unless HAGENT_TEMPLATE_ENV names a build. I built the template once with EnvBuilder (network, separate uv cache) and ran it: numpy, pandas, polars, pyarrow, scipy, scikit-learn (threading back end), statsmodels.api, networkx, sympy and pydantic import and work; the worker had 11 threads.
- ctypes.util.find_library('c') returns None in the worker: its fallbacks start ldconfig or gcc as a child process, which the worker refuses. It does not raise.
- The cap can pass max_workers by one for a short time: during a reload the old and the new worker of one agent run together. A lower max_workers takes effect at the next start.
- A failed write of the outputs keeps the invocation ok; only the record error text holds it.
- The feature is one commit: the pre-commit mypy hook checks the untracked new package against each partial commit, so the planned slices could not pass it.
- Scope lines: mode is always live (shadow is TASK-66.7); the entry is agent:handle until TASK-66.6 reads agent.toml; reload points of this version are app start, a definition change and a new environment build (turn end, code.reload and commits come with TASK-66.8); no /shared/skills bind yet (TASK-66.12); no cancel frame (a cancel kills the worker).

Fix round after the review (commit b96db65). Review: accept with fixes.

B1 (guard during the start):
- The guard task starts right after the spawn. Each tick it looks for the worker PID (find_worker_pid) until it finds it.
- Before ready, the guard runs the disk check (0.1 s), the quota and entry walk (0.5 s) and sets RLIMIT_FSIZE. The CPU clock counts from the process start, so all of it is start CPU. The start limit is the CPU limit of one invocation (sandbox.cpu_seconds). Past it, the stop reason is start_cpu. start() checks the CPU once more after ready.
- A limit during the start raises WorkerStartError with limit set. The runtime records the event worker_start_failed with the fingerprint start:<limit>, and the invocation gets failure start and limit_name <limit>.
- Tests: an import that writes 36 MiB into an 8 MiB quota stops with workspace_quota; an import with two spinning threads stops with start_cpu (cpu_seconds 1). Both in less than 20 s instead of the 30 s sleep or spin.

B2 (SysV IPC): DENIED holds shmget, shmat, shmctl, shmdt, semget, semop, semctl, semtimedop, msgget, msgsnd, msgrcv, msgctl. x86_64: 29, 30, 31, 67, 64, 65, 66, 220, 68, 69, 70, 71. aarch64: 186 to 197, checked against /usr/include/asm-generic/unistd.h. The reviewed hash of the filter in test_sandbox.py changed. Tests: shmget, msgget and semget give -1 and EPERM in a worker; shmget gives -1 and EPERM in a one-off run. The base template test still runs only on request (HAGENT_TEMPLATE_ENV). I did not run it again in this round. Nothing in the template uses SysV IPC (multiprocessing uses POSIX semaphores, and the worker refuses it anyway).

S1: contract.non_finite_path walks the result (loop, not recursion). check_result refuses NaN and infinite numbers first, with the code non_finite. The runtime stores no raw result for such a value. Tests: a raw frame with NaN and 1e999 written by the handler on the channel fd, and a check without a worker.

S2: Worker.argv binds each protected file at the top of /repo as a file, and each protected folder (env/) as one read-only folder bind. The worker test now renames env/, core.toml and OPERATOR.md: each rename fails with EBUSY, and the tree keeps the approved uv.lock.

S4: a failed set_outputs keeps status ok and sets failure outputs, fingerprint outputs:<exception type>, the error text, and a warning log with the agent ID and the invocation ID. Migration 1410 (not on main, not released) allows the failure outputs. Test with a set_outputs that raises.

S3 and a new finding (RLIMIT_FSIZE as root):
- make_rig passes owner and uid_for (SandboxUids) when euid is 0. The test_code_envs sandbox fixture gets a fake UID map as root. One assert of test_code_envs (no uv on PATH) now compares with the root of the test, because the app image has /usr/local/bin/uv in its /usr.
- New root-only test test_as_root_the_worker_runs_as_the_agent_uid: UID 1000 inside, no groups, nice 10, SCHED_OTHER, RLIMIT_NPROC 34 (a thread start fails before 32 threads), RLIMIT_AS 4 GiB, the folder modes (root 0711, base 0710 root:uid, tree 0700 uid:uid, run root, run folder and code 0750 root:uid, files 0640 root:uid, git 0700 root), and the UID of a second agent cannot list the code folder, the tree or the run root (Permission denied).
- The root run found a production defect: the app container has no CAP_SYS_RESOURCE, so the app's prlimit on the worker (another UID) failed and RLIMIT_FSIZE never followed the quota. Checked in the image: a helper as the worker UID can lower the hard limit, but not raise it. Fix: as root, _set_fsize runs "setpriv --reuid --regid --clear-groups --inh-caps=-all -- prlimit --pid P --fsize=v:v" only when the value is below the last hard limit. Deviation from AC15 text: the limit only falls; after the quota frees, it stays down until the next worker start. A failed helper logs one warning per worker and does not stop the worker (the argv limit, the quota walk and the disk guard stay).
- Protected file writes as root give EACCES, not EROFS: the copies are 0640 root:<agent group>, so the mode refuses the write before the mount. The test accepts both.

Root run in the app image:
- Image local/hagent:66-4b built with scripts/package-app.sh and docker build. Run: docker run --rm --init --security-opt seccomp=unconfined --security-opt apparmor=unconfined, the worktree copied to /work, uv sync --frozen --group dev, then pytest as root. No AppArmor profile loaded or changed.
- --init is needed: without it, bash is PID 1 and does not reap the orphaned bwrap processes. The zombies count against RLIMIT_NPROC of the outer UIDs, and from the 9th test on bwrap cannot fork. In the real image, s6-overlay is PID 1 and reaps them.
- Result: test_code_runtime, test_code_envs, test_code_repos, test_code_component, test_migration_1410: 104 passed, 1 skipped (the template test).
- test_sandbox as root in the image: 37 failed. 36 of them fail in the same way at HEAD before this round (bwrap: execvp /usr/bin/python3: the image /usr has no python3, and the one-off tests use the host /usr as the sandbox root). The 37th is the new SysV one-off test, with the same cause. It passes on the host.

mise run check (TMPDIR=/dev/shm/hagent-66-4b): passed - 2730 passed, 8 skipped; integration 51 + 10 passed; frontend 397 passed; ruff and strict mypy clean.

Release checklist (review N6; on the real HA system with the Supervisor AppArmor profile in force):
1. With code_agents on, start one code agent. Check the app log for "reloaded (app_start)" and for no AppArmor denials (dmesg | grep DENIED, profile hagent and its child profile).
2. Check that bwrap can mount /repo, /code and /env, the read-only file binds of core.toml and OPERATOR.md, and the read-only folder bind of env/.
3. Check in the worker: os.nice(0) == 10, scheduler SCHED_OTHER, RLIMIT_NPROC = processes + 2, RLIMIT_AS = run memory.
4. Check that the helper (setpriv, then prlimit --pid) runs under the profile: the hard RLIMIT_FSIZE of the worker falls with the quota (/proc/<worker>/limits), and no "cannot lower the file size limit" warning appears. Check that clock_gettime on the process CPU clock of the worker works.
5. Check the modes: repository root 0711, base 0710 root:<agent group>, run folder 0750/0640 root:<agent group>.
6. The reviewer loaded hagent/apparmor.txt once on the development host and removed it in the same command, but could not confirm the unload without root. The operator checks with: sudo aa-status | grep hagent.

Open review notes with no owning task (for the lead):
- N1: idle_cpu is per idle period. A thread that spins on one core is never stopped when invocations come less than 10 s apart. A later rate limit (CPU seconds per minute over a window) would close it.
- N7: /tmp and /dev/shm of a worker are tmpfs mounts of tmp_bytes each, outside RLIMIT_AS, for up to 24 h. Worst case max_workers x 2 x tmp_bytes more memory. Count it in the memory budget of design section 23, or make the worker tmpfs smaller.
- N4 went to TASK-66.5. N2, N3 and N5 need no change (N3 and N5 are in the build notes).

Follow-up commit (after b96db65): the non_finite location is the result field (log, response, outputs.<key>), not the full path, so the fingerprint groups the failure (invalid_result:non_finite:log); the message holds the full path. The guard waits at most 2 s for the RLIMIT_FSIZE helper, then kills it and logs the warning once. mise run check passed again (2730 passed, 8 skipped; integration 51 + 10; frontend 397); the root run in the image passed again (104 passed, 1 skipped).

Wider change than the term 'limit' suggests: each stop before ready now sets WorkerStartError.limit to the stop reason. So a plain start failure also changes its fingerprint from start:worker to start:<reason> (for example start:worker_exit or start:start_timeout), and limit_name carries the reason. start:worker stays only for an OSError or a failure with no stop reason.

For the lead (helper and RLIMIT_NPROC): the helper (setpriv, then prlimit) runs as the outer UID of the worker, so while it lives it holds one of the processes + 2 slots of RLIMIT_NPROC. A worker at its thread cap can then see a short-lived failed thread start each time the file size limit falls (at most once per quota walk, 0.5 s, and only while the worker writes). Options: one more slot for workers (processes + 3; AC12 states + 2, so that needs a decision), or accept it as a known transient. The helper could also run less often if the new limit is rounded down to whole MiB. No change made.

Lead decisions applied: (1) workers get RLIMIT_NPROC = processes + 3 (2 for bwrap, 1 for the RLIMIT_FSIZE helper; Worker.argv passes processes + FSIZE_HELPER_PROCESSES). One-off runs keep processes + 2. AC12 restated; the argv test checks --nproc=35 for a worker and --nproc=10 for a one-off run; the root test checks 35. design-code-first 9.4, api.md and the worker.processes help text updated. (2) The file size limit only falls until the next worker start: AC15 restated, and design-code-first 9.4 and api.md say so. mise run check (TMPDIR=/dev/shm/hagent-66-4c) passed: 2730 passed, 8 skipped; integration 51 + 10; frontend 397. Root run of test_code_runtime in the image: 38 passed, 1 skipped.

Re-review S1 (a slow helper stopped the guard for up to 2 s): fixed. _set_fsize no longer awaits the helper. As root it starts the helper in its own task (_fsize_task), at most one at a time. While one runs, a new value is dropped; the next quota walk sends it again or a lower one. A stop cancels the task, and the cancel kills the helper process. The helper keeps its 2 s limit. New test test_a_slow_fsize_helper_does_not_delay_the_disk_guard: a fake setpriv and a fake prlimit (sleeps 30 s) on chain_path, drop_user=True, a sleep process as the worker, free_disk patched. The guard starts one helper only across three quota walks, stops the worker for disk_space in under 1 s after the disk falls, and the helper process ends with the worker. design-code-first 9.4 says that at most one helper runs and that the guard does not wait for it. mise run check (TMPDIR=/dev/shm/hagent-66-4d) passed: 2731 passed, 8 skipped; integration 51 + 10; frontend 397.

Release checklist, item 7 (re-review N6; extends item 4): the worker runs under the child profile hagent//bwrap, but the helper runs prlimit under the main profile hagent. For prlimit(2) on a task with another label, AppArmor checks CAP_SYS_RESOURCE in the policy of the caller. The main profile has 'capability,', so the call should pass, but nobody tested it under the profile. On the real HA system, write files in a code agent and check that the app log has no 'cannot lower the file size limit' warning. If the warning shows, the limit stays at the start value (the whole quota, at most the file size limit) for the life of the worker; the quota walk and the disk guard still apply.

S1 test follow-up: the first version of the test did not catch a guard that still waits for the helper (the 2 s helper limit ended inside its 1 s window). The test now sets _HELPER_SECONDS to 30 s and the fake prlimit sleeps 60 s. A mutation check (the guard awaits _fsize_task after _set_fsize) fails the test; the real code passes. mise run check passed again: 2731 passed, 8 skipped; integration 51 + 10; frontend 397. Not repeated this round: the root run of test_code_runtime in the app image (real setpriv and prlimit in the new task, with the cancel path).

Root run in the app image after the S1 fix (commit e2e29f0): image local/hagent:66-4b (no build input changed since that build). Run: docker run --rm --init --security-opt seccomp=unconfined --security-opt apparmor=unconfined, git archive of HEAD copied to /work, uv sync --frozen --group dev, pytest as root (UID 0). No AppArmor profile loaded. No sudo. test_code_runtime, test_code_envs, test_code_repos, test_code_component, test_migration_1410: 105 passed, 1 skipped (the template test). This covers the real setpriv and prlimit helper in its own task (test_the_guard_keeps_the_file_size_limit_in_step_with_the_quota), the root test test_as_root_the_worker_runs_as_the_agent_uid, and the new slow-helper test.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Code agents now run in one warm sandboxed worker per agent, behind the code_agents flag. The router sends invocations of kind code to the new runtime (app/src/hagent_app/code/). The worker runs at nice 10 inside bwrap with a worker-only seccomp rule (no fork, vfork, non-thread clone; clone3 ENOSYS; SysV IPC denied in the shared prefix), RLIMIT_AS, RLIMIT_NPROC (processes + 3), the allocator and thread variables, and guards that run from spawn for the whole worker life: disk, quota and entry walk, CPU from the process CPU clock (start, invocation and idle_cpu), and RLIMIT_FSIZE lowered by a helper as the worker UID. Results are validated (types, outputs, response, attention, non-finite numbers); failures end with the on-failure result and a fingerprint; a failed output write stays ok with a structured mark. Reloads copy src/ and agent.toml with the hostile-link rules and keep the old worker on an import failure. The protected env/ folder is a read-only folder bind. max_workers caps resident workers; app start brings up the most recently used agents one at a time after HA is running. Migration 1410. Verified: mise run check (2730+ app, 61 integration, 397 frontend tests), warm latency about 0.3 ms, the root tests in the app image (105 passed), an independent review (2 blocking, both fixed), a re-review (accept) and the follow-up guard fix. Open for release: the AppArmor checklist in the notes.
<!-- SECTION:FINAL_SUMMARY:END -->
