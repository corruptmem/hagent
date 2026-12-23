---
id: TASK-36
title: 'Sandbox tool group: run bash and Python in the isolated sandbox'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 03:28'
updated_date: '2026-11-24 10:39'
labels:
  - feature
dependencies:
  - TASK-34
  - TASK-35
priority: high
ordinal: 39000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the sandbox from the runtime that TASK-34 chooses. A new tool group, sandbox, lets an agent run a bash command or a Python script in a network-isolated light container. The agent's workspace (TASK-35) is the only writable folder, mounted at a fixed path, so files that the data tools wrote are there, and files that the code writes stay for later turns and for the workspace tools. The root file system is read-only and holds bash, coreutils, Python, pandas, numpy and scipy. The tool returns the exit code, stdout and stderr (clipped to the tool result limit), the run time and the list of files that changed. Images and other binary outputs stay as files; the tool lists them.

Limits come from the definition, with settings defaults: CPU time, wall time, memory, processes, output size, and runs per turn. The sandbox group is off by default. A run counts as a tool call for the turn limits, is recorded in the trace and the audit log, and can need approval like other tools. The Supervisor privileges that TASK-34 found go into config.yaml with a comment, and the README and DOCS explain them.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 sandbox.run runs a bash command or a Python script in the sandbox and returns exit code, clipped stdout and stderr, run time and changed files
- [x] #2 Code in the sandbox sees only its own workspace (read-write) and the read-only sandbox root; tests prove it cannot read the app data folder, another agent's workspace, the app environment, or reach any network address
- [x] #3 CPU time, wall time, memory, process and output limits apply from the definition and settings; a run that passes a limit stops and reports which limit
- [x] #4 The sandbox group is off by default; a definition without it cannot call sandbox tools (out-of-scope test); runs appear in the trace and audit log and follow the approval settings
- [x] #5 The app image builds with the sandbox root file system; mise run smoke-app passes and runs one sandbox command in the built image
- [x] #6 config.yaml, README, DOCS, docs/design.md and docs/api.md describe the sandbox, its privileges and its limits; mise run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. app/src/hagent_app/sandbox/: seccomp.py (user-namespace BPF prefix + pinned harness 0.68.0 filter, lazy import, fail closed), launcher.py (choom/setpriv/prlimit/bwrap chain from the spike; --bind-fd of an O_PATH workspace fd; code passed by memfd --file into /tmp, never from the workspace; python3 -I, bash --noprofile --norc, HOME=/tmp, PYTHONNOUSERSITE/PYTHONSAFEPATH; asyncio reader with output cap; wall-time kill of the process group; CPU hard=soft+1 so SIGXCPU names the limit), uids (migration 1120_sandbox_uids.sql, one never-reused UID per agent), service (probe at start, status, runs-per-turn counter by invocation, quota policy).
2. Ownership: chown walk (no symlink follow) of the workspace to its UID before each run, under the workspace lock; the lock is held for the whole run.
3. Quota: RLIMIT_FSIZE = min(file limit, free quota); poll usage during the run and kill at the quota (limit workspace_quota); after the run, if still over quota, keep files, report it, and refuse new runs until files are deleted.
4. Tool sandbox.run (group sandbox, writes+audited, approval like other tools; needs the workspace group): exit code, clipped stdout/stderr, seconds, limit, changed files (created/modified/deleted).
5. Definition tools.sandbox (off) + sandbox limits (null = settings); setting sandbox_limits; GET/POST /api/sandbox status/probe; wire into default_components; python -m hagent_app.sandbox.probe for live checks.
6. Image: rootfs stage + bubblewrap/util-linux in hagent/Dockerfile; hagent/apparmor.txt; smoke-app loads the profile (sudo apparmor_parser), runs the container with the Supervisor security options, asserts the probe and runs one pandas command.
7. Tests: one per isolation claim (skip with reason when bwrap or root is missing), out-of-scope, limits, quota, trace/audit; frontend form/settings/help; docs (design 8/19.1, api, README, DOCS, config.yaml comment, CHANGELOG).

Review-36 fixes: H1 block-based quota count (sandbox and files.py), seccomp fallocate mode!=0 EPERM, disk-space guard (setting sandbox_min_free_disk_mb) before and during runs, RLIMIT_FSIZE cap 64 MiB and nofile 64. M1 memory per process with a run cap (memory x processes), default processes 16, nice 19 + SCHED_IDLE. M2 umask 077, 0600 database files, /data 0711, AppArmor child denies database files, smoke checks modes. M3 seccomp keyring calls EPERM, keyctl session - in the chain, isolation check. L1 escape non-UTF-8 names. L2 workspace.clear tool. L3 same_uid needs an opt-in. L5 lower maxima, settings value is a ceiling. N1 more seccomp denies, N2 filter hash test, N4 no-follow walk, N5 limit_hint, N6 strip mode bits, N7 UID range doc and check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Reference (lead): use the harness BubblewrapSandbox / Shell capabilities around the TASK-35 workspace, with the hardening that TASK-34 finds, unless TASK-34 shows they cannot be made a real boundary.

Implementation (task-36):
- Code: app/src/hagent_app/sandbox/ (seccomp.py, launcher.py, service.py, component.py, checks.py, __main__.py), tools/sandbox_tools.py, migration 1120_sandbox_uids.sql, hagent/apparmor.txt (copy of the spike profile), hagent/Dockerfile stage sandbox-root plus bubblewrap and util-linux.
- Chain as in the spike: choom, setpriv (as root only), prlimit, bwrap. Seccomp: the pinned harness filter (pydantic-ai-harness==0.68.0) with the user namespace prefix; a test checks that it loads, and a missing filter stops every run and makes the probe fail.
- One UID per agent workspace from the sandbox_uids table (200001 upwards, never reused). The probe uses 200000. Before each run the app gives every workspace entry to that UID (no symlink follow).
- bwrap binds the workspace by path, not --bind-fd: after setpriv the chain is not dumpable, so /proc/self/fd is not readable (found in the root-mode test). The app adds only the search bit for others to the data folder and workspaces/.
- No workspace file runs because of its name: code goes by bwrap --file into the private /tmp; python3 -I or bash --noprofile --norc; HOME=/tmp, PYTHONSAFEPATH=1, PYTHONNOUSERSITE=1. Test plants json.py, sitecustomize.py, .pth, .bashrc and others.
- Quota decision: RLIMIT_FSIZE is the free quota at start; the run holds the workspace lock; a watch counts the workspace about every 0.5 s and stops the run at the quota or the entry limit (limit workspace_quota or workspace_entries). If the workspace is still over a limit after the run, the files stay, the result says so, and new runs and tool writes fail until the agent deletes files. Every walk has a bound. Entries with the .hagent-tmp- prefix count too.
- Limits: definition sandbox.* > setting sandbox_limits > built-in (CPU 30 s, wall 60 s, memory 1024 MiB, 64 processes, 32 KiB output per stream, 10 runs per turn). CPU hard = soft + 1, so SIGXCPU names cpu_time. Wall time and output stop the run. Memory, processes and file size make a system call fail; the result names them from the error text, so code that catches MemoryError keeps running and the run then shows no limit.
- Runs per turn are counted by invocation ID in the service (no runner.py change). Calls without an ID share one count.
- Probe at start; GET /api/sandbox and POST /api/sandbox/probe; Settings screen section with status and a re-check button; the tool error carries the probe reason (code unavailable). python -m hagent_app.sandbox runs the probe, the isolation checks and a pandas run (live check for the lead).
- Image growth: COPY of /opt/sandbox-root is 369 MB (352 MiB), bubblewrap+util-linux layer 0.5 MB. Spike: 353 MiB.
- Tests: app/tests/test_sandbox.py runs real bwrap with a root file system from the host /usr. It skips with the probe reason when bwrap cannot run. The UID-separation, process-limit and read-back tests need root: they skip in CI as non-root; I ran the whole file locally under sudo. In same_uid mode (no root) the chain sets no process limit.
- Smoke: spikes/task-21/smoke.sh loads hagent/apparmor.txt with sudo apparmor_parser, starts the app with seccomp=unconfined and apparmor=hagent, waits for the probe line and runs python -m hagent_app.sandbox: 16 isolation checks and the pandas run pass.
- Open: live HA OS checks 2 and 4-7 of the spike (profile accepted by the HA OS parser, Supervisor label, Docker masks, feature flags, a run inside the real app). The app reports a failed probe on the Settings page and in the tool error.

Validation (2026-11-22):
- AC1: test_run_returns_output_exit_code_and_changed_files, test_bash_runs_and_sees_files_that_tools_wrote (real bwrap); smoke-app science run.
- AC2: test_isolation_claim[*] (16 checks: network TCP/loopback/DNS/abstract Unix/interfaces, app data folder + other workspace + app Python absent also via /workspace/.., no /proc, environment without the app token, UID, setuid, chroot, new user namespace, signal to the app, read-only root, no_new_privs, workspace writable), test_the_network_namespace_alone_blocks_the_network (seccomp off), test_no_connection_reaches_the_host; the same checks pass in the built image (smoke-app). Root-only: test_each_workspace_runs_as_its_own_uid.
- AC3: cpu/wall/memory/output/file-size/quota/entry-limit tests; process limit root-only (run under sudo, 47/47 three times). Memory, process and file-size limits make a system call fail and are named from the error text (see notes above), not by a kill.
- AC4: test_the_sandbox_group_is_off_and_needs_the_workspace, SANDBOX_CASES in test_tool_executor (tool_off, invalid_arguments, sandbox_run_limit, unavailable, workspace_quota: no run reaches the sandbox, no file changes, audit row denied), test_sandbox_run_follows_the_approval_rules, test_sandbox_run_in_a_test_invocation_runs_no_code, test_sandbox_run_uses_the_invocation_agent_and_is_audited, test_sandbox_run_is_a_tool_call_in_the_trace.
- AC5: mise run smoke-app passed twice (last run after all merges): the image builds with /opt/sandbox-root, the app probe works under apparmor=hagent and seccomp=unconfined, python -m hagent_app.sandbox passes.
- AC6: config.yaml comment (no privilege change, apparmor.txt), README section, DOCS.md section, design.md sections 7.1, 7.2, 8 and 19.1, api.md (definition fields, sandbox_limits setting, Code sandbox section). mise run check passed: lint, mypy, 1664 app tests (3 root-only skips), integration 43+10, frontend 202.

Review-36 fixes (commit f256078):
- H1: every quota count uses max(st_size, st_blocks*512) (sandbox service and workspace/files.py; listing used_bytes too). Seccomp prefix refuses fallocate with mode != 0 (EPERM). Disk guard: a run does not start, and a running one stops with limit disk_space, when the data folder has less free space than the new setting sandbox_min_free_disk_mb (default 1024 MiB); checked about every 0.5 s. RLIMIT_FSIZE is the free quota, at most 64 MiB (was 1 GiB); nofile 64 (was 256). Remaining bound for unlinked or O_TMPFILE files: file size limit x 64 open files x processes between two guard checks; a separate file system would close it but needs privileges. Tests: test_kept_disk_blocks_count_for_the_quota (seccomp off), isolation check fallocate_keep_size, test_the_disk_guard_refuses_a_run_on_a_full_disk, test_the_disk_guard_stops_a_run_that_fills_the_disk (55 unlinked open files).
- M1: memory_mb is per process (help and docs say so). New sandbox_limits field run_memory_mb (default 4096) caps memory x processes; the app lowers the process limit to fit. Default processes 8. Chain adds nice -n 19 and chrt --idle 0 (L4). Tests: test_memory_times_processes_fits_the_run_memory, chain argv test.
- M2: umask 077 in main(); App.start sets /data 0711 and removes group/other bits of files at the top of the data folder (storage/modes.py, test in test_app.py). AppArmor child profile denies /data/*.db*, /data/*.sqlite*, /data/options.json, /data/link_secret. Smoke checks /data 711 and every data file 600 (passed).
- M3: seccomp refuses keyctl, add_key, request_key; the chain starts with keyctl session - (keyutils in the image). Isolation check keyring (EPERM in tests and in the image).
- L1: names that are not UTF-8 show as \xNN escapes in sandbox results and workspace listings (test with b'bad\xff.txt'). L2: new tool workspace.clear (writes, approval rules, out-of-scope cases, invocation-agent test). L3: without root the probe reports unavailable unless HAGENT_SANDBOX_SAME_UID=1 (test). L4: see M1. L5: maxima lowered (cpu/wall 600, memory 8192, processes 64, output 1024 KiB, runs 20); the settings value (or default) is a ceiling that a definition can only lower (test).
- N1: prefix also refuses bpf, perf_event_open, userfaultfd, modify_ldt, kexec_*, open_by_handle_at, fanotify_init, fsopen/fsconfig/fsmount/fspick/open_tree/move_mount, mount_setattr. N2: SHA-256 test of the whole filter. N3: smoke prints the package versions (not pinned). N4: sandbox walk opens each folder with O_NOFOLLOW relative to its parent (scandir on the descriptor). N5: limit holds only signal/app limits; memory/processes/file_size from error text go to limit_hint. N6: give_to clears setuid/setgid/sticky/group/other bits before and after each run (root test). N7: UID range 200001-299999 in DOCS and design; a warning when a run takes over a folder of another sandbox UID.
- Other tests adapted to block counting (test_workspace, test_tool_results quota test).
- Validation: mise run check passed (1680 app tests, 4 root-only skips; integration 43+10; frontend 202). Root-mode sandbox tests under sudo: 59/59. mise run smoke-app passed (modes, versions, 18 isolation checks, pandas run).

Review-36b fixes (commits 1907568, e7beff2):
- H1-a: every entry kind (folders, symlinks, other) and the workspace folder itself count with max(st_size, st_blocks*512) in the sandbox service and in workspace/files.py; the entry limit stays. Test test_folder_blocks_count_for_the_quota (400 folders filled with long names and emptied -> workspace_quota); it needs a disk-backed file system and skips on tmpfs with a reason. Passed on ext4 (pytest --basetemp on ext4, and the root-mode run in /var/tmp). Tests that compared exact byte counts now use the block-based helper.
- Disk guard: statvfs every 0.1 s (was 0.5 s); the workspace walk stays at 0.5 s. Measured in the app image on a 3 GiB tmpfs /data (memory speed, worst case), writers to O_TMPFILE files: 3 writers -> limit disk_space after 0.41 s, lowest free 865 MiB (158 MiB past the 1024 MiB floor); 5 writers -> limit disk_space after 0.40 s, but free space reached 0 (about 5 GB/s). Bound: write rate x 0.1-0.4 s. HA OS keeps /data on ext4 (eMMC/SD/SSD), which is much slower. Documented in design 19.1, api.md and the help text (set a larger floor on fast storage). I skipped the loop-ext4 measurement on lead instruction.
- M1-a: --remount-ro /dev after the /dev/shm tmpfs; seccomp refuses memfd_create (x86_64 319, aarch64 279) and memfd_secret (447). ctypes callbacks still work (test, and the science run in the image now makes one). Isolation checks memfd (EPERM) and dev_read_only (EROFS), in tests and in the image.
- M1-b: --nproc is processes + 2 (bwrap uses 2). Help text names the effective default (4096 / 1024 = 4).
- M3-a: the launcher removes the exact first line 'Joined session keyring: N' from stderr and from stderr_bytes; unit test; the image science run requires empty stderr.
- Note: design 19.1 says that the sandbox needs a reaping PID 1 (s6).
- Validation: mise run check passed (1684 app tests, 5 skips: root-only and tmpfs); root-mode sandbox tests under sudo on ext4: 64/64; mise run smoke-app passed (44 PASS lines, including modes, memfd, dev_read_only and the science run).

Lead review: merged into impl2 (a898c18, fixes 6a43bfb and e9d145d). Security review: 1 high, 3 medium, 5 low, 7 notes, all fixed; verification review: M2 and M3 hold, H1 and M1 partial, then fixed (folder blocks, disk guard at 0.1 s with a documented bound, read-only /dev, memfd blocked). mise run check passes on impl2: 1684 app (5 root-only skipped), 53 integration, 202 frontend tests. The task stays In Progress until the spike live checks 2 and 4-7 pass on the live HA OS install (AppArmor profile loads, label, /proc masks, a real sandbox run).

Live HA OS check (2026-11-22): 0.3.0 failed to load the profile. HA OS 18.1 ships AppArmor parser 3.1.7 (no abi/4.0, no userns rule). The Supervisor then started the app under docker-default, and the sandbox reported 'Failed to make / slave'. 0.3.1 (197459d) uses abi 3.0 and drops the userns rule. On 0.3.1 the Supervisor loads the profile (apparmor: profile, rating 8), and the start-up probe reports 'the code sandbox works (isolated_uid)'. The smoke test passes with the new profile on an Ubuntu host that restricts unprivileged user namespaces. Still open: a sandbox.run call from a real agent turn, and a direct check of the process label and /proc masking (the SSH app has no docker access).

Live evidence (2026-11-24): sandbox.run is used from real agent turns on HA OS (the live heating agent's reviews call sandbox.run, e.g. four runs in the 2026-11-24 00:00 review); GET /api/sandbox reports available, mode isolated_uid, rootfs /opt/sandbox-root. Not verifiable without Docker access: a direct check of the process AppArmor label and /proc masking from the host (the SSH app has no docker access); the start-up probe and the real-bwrap tests cover the isolation claims. All ACs were already checked; closing.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added the sandbox tool group: sandbox.run runs bash or Python in a bwrap sandbox built from the task-34 launcher (seccomp prefix + pinned harness filter, one never-reused UID per workspace, no /proc, no network, read-only Debian root file system with pandas/numpy/scipy in the image). The workspace is the only writable folder; the run holds the workspace lock, and the quota and entry limit cover sandbox writes (watch during the run, block new runs and writes after an overrun). Limits come from the definition, then the sandbox_limits setting. The app probes the sandbox at start and reports the result in GET /api/sandbox, the Settings screen and the tool error. Verified with real-bwrap tests for each isolation claim (root-only tests run under sudo), executor/turn tests for scope, approval, audit and trace, mise run check, and mise run smoke-app in the built image. Open: spike live checks 2 and 4-7 on HA OS.
<!-- SECTION:FINAL_SUMMARY:END -->
