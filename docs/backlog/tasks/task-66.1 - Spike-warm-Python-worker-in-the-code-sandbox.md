---
id: TASK-66.1
title: 'Spike: warm Python worker in the code sandbox'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 04:38'
updated_date: '2026-11-28 11:36'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66
priority: high
type: spike
ordinal: 78000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Prove the worker model of docs/design-code-first.md section 9 before the build. Pass two pipes (fds 3 and 4) through the launch chain (setpriv, bwrap, keyctl, nice) and frame JSON messages over them; measure start time and warm round-trip latency under nice 19 and SCHED_IDLE on the app image; measure per-invocation CPU time from the host side in /proc; check RLIMIT_AS and the disk guard for a long-lived process; measure the image size of a uv-managed CPython 3.14 in the sandbox root. Record results in spikes/.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A worker in the real sandbox answers 1000 invocations over inherited pipes, with the seccomp filter unchanged
- [x] #2 The spike README records start time, warm latency (median and p95), per-invocation CPU measurement accuracy and the image size change
- [x] #3 The spike states whether the 100 ms target holds and which design changes it needs
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Build the app image locally (scripts/package-app.sh, docker build). Build a spike image on top: a uv-managed CPython 3.14 in /opt/sandbox-root and a 3.14 environment with numpy and pandas, bound at /env.
2. Write a host-side runner that imports the production launcher (launch_argv, seccomp_filter, Limits, Runtime) unchanged, places two pipes at fds 3 and 4, and starts a worker bootstrap. Frame messages as 4-byte big-endian length plus UTF-8 JSON.
3. Run in the container as root with the app AppArmor profile (hagent/apparmor.txt), seccomp=unconfined, as the Supervisor does.
4. Measure: start time (plain and with pandas, 3.13 and 3.14); warm round trip for 1000 invocations (median, p95) under nice 19 and SCHED_IDLE, idle host and with CPU load; per-invocation CPU from /proc stat and schedstat against the worker self-report.
5. Check RLIMIT_AS in a long-lived worker (MemoryError and recovery, VmSize growth), and the disk guard between invocations (background thread writes).
6. Measure the image size change of CPython 3.14 (and the libraries as an extra point).
7. Write spikes/66.1-warm-worker/README.md (ASD-STE100) with results, verdict on 100 ms, and design change proposals. Commit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike in spikes/66.1-warm-worker/ (README.md has the full results and the design proposals). No production code changed. The host side imports launch_argv and seccomp_filter unchanged and passes two pipes at fds 3 and 4.

Results (Ryzen 5 6600U, 2 CPUs by cpuset, app AppArmor profile):
- Channel: 1000 of 1000 invocations answered in each run. The filter refuses AF_INET, Unix connect and memfd_create in the worker. bwrap closes its --file and --seccomp fds. EOF reaches the app 1.0 ms after a worker kill.
- Start: 29 ms bare 3.14, 281 ms (108 MiB RSS) with numpy and pandas, 1082 ms (239 MiB RSS) with the template imports.
- Warm round trip: 0.052 ms median, 0.094 ms p95 (72 B); 0.104 / 0.140 ms (5 KiB event); about 0.45 / 0.56 ms with the CPU reads and the process walk. A tool call costs 0.051 ms.
- Load in another container (equal cgroup weights): 10 ms of CPU work takes 16.1 ms with the full chain, 10.1 ms at nice 0 to 10. CPUs left to the other container: 2.00 alone, 1.41 SCHED_IDLE, 1.37 nice 19, 1.02 nice 10, 1.09 nice 5, 1.01 nice 0. With two more busy loops in the app container (it wants 3 of 2 CPUs), the other container keeps 1.03: the cgroup weights cap the app container at half.
- All CPUs busy in the app container: 10 ms of CPU work takes 3.6 s with SCHED_IDLE, 728 ms at nice 19, 108 ms at nice 10, 42 ms at nice 5, 20 ms at nice 0. One busy loop on 2 CPUs: 10.1 ms.
- CPU: /proc stat is wrong by up to 10 ms (ticks). The process CPU clock and the schedstat sum agree with the worker to 0.1 ms. The schedstat sum loses exited threads. CPU of background threads between invocations is not seen by a per-invocation meter (295 ms in the test).
- RLIMIT_AS 2048 MiB and 8 processes on 6 CPUs: polars hangs (thread start fails). On 1 CPU it works (8 threads). With 64 processes on 6 CPUs it aborts. MALLOC_ARENA_MAX=2, ARROW_DEFAULT_MEMORY_POOL=system and POLARS_MAX_THREADS=2 with 16 processes work (589 MiB, 13 threads on 6 CPUs, 11 on 1 CPU). Own UID per variant gives the same results. MemoryError recovers. No growth over 1000 invocations.
- Disk guard: a thread fills the disk between invocations. A guard for the life of the worker stops it at the threshold.
- Image: CPython 3.14.8 adds 134 MB on disk, 43.8 MB compressed. The template environment is 952 MB (274 MB compressed), in /data in the design.

Verdict: the 100 ms target holds for the channel. It needs design changes: no SCHED_IDLE and nice 10 for the worker (cgroup weights, not nice, cap the share against HA Core); the worker as one process (worker-only seccomp rule refuses fork, clone3 returns ENOSYS) so RLIMIT_AS bounds it; fd numbers by argument; the process CPU clock plus idle CPU metering; allocator and thread variables; guards for the worker life with prlimit for the file size; mount points in the sandbox root; a start of at most max_workers workers at app start, one at a time, after the HA link is up.

Review round (review66.1 findings F1-F12): applied to the README. New runs: rate_other_* and rate_other_cap (F2), memory with own UIDs and memory_1cpu (F7, F11), latency_event_sampled with the process walk in the cost (F10). Build notes: frame length check on the app side (F4), tokio hint pattern (F5), posix_spawn DUP2 (F6). Not measured: several busy workers, the worker-only seccomp rule with the template, more than 6 CPUs.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Spike done (spikes/66.1-warm-worker/). A warm worker in the production sandbox chain answered 1000/1000 invocations over inherited pipes with the seccomp filter unchanged. Warm round trip 0.05-0.10 ms median, 0.09-0.14 ms p95; one tool call 0.05 ms; with the CPU sample and process walk 0.45 ms median. The 100 ms target holds. Design changes needed (README proposals, independently reviewed, review fixes applied): worker at nice 10 without SCHED_IDLE; worker as one process (worker-only seccomp rule refusing fork, clone3 ENOSYS) so RLIMIT_AS bounds it; fd numbers by argument; process CPU clock plus idle metering; allocator and thread caps; lifetime disk/quota guards with prlimit; mount points in the sandbox root; at most max_workers started at app start, one at a time, after the HA link. CPython 3.14 adds 134 MB (44 MB compressed). Verified by the recorded results files and an independent review (accept with fixes; fixes applied).
<!-- SECTION:FINAL_SUMMARY:END -->
