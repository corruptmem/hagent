---
id: TASK-66.1
title: 'Spike: warm Python worker in the code sandbox'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-28 04:38'
updated_date: '2026-11-28 11:15'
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
- [ ] #1 A worker in the real sandbox answers 1000 invocations over inherited pipes, with the seccomp filter unchanged
- [ ] #2 The spike README records start time, warm latency (median and p95), per-invocation CPU measurement accuracy and the image size change
- [ ] #3 The spike states whether the 100 ms target holds and which design changes it needs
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
- Start: 29 ms bare 3.14, 281 ms with numpy and pandas, 1082 ms with the template imports.
- Warm round trip: 0.052 ms median, 0.094 ms p95 (72 B); 0.104 / 0.140 ms (5 KiB event); about 0.26 / 0.44 ms with the CPU reads. A tool call costs 0.051 ms.
- Load in another container: no real effect (10 ms of CPU work takes 16 ms). One busy loop in the app container on 2 CPUs: no effect (10.1 ms). All CPUs busy in the app container: 10 ms of CPU work takes 3.6 s with SCHED_IDLE, 728 ms at nice 19, 108 ms at nice 10, 42 ms at nice 5, 20 ms at nice 0. Trivial invocations with SCHED_IDLE: 9 ms median, 32 ms p95.
- CPU: /proc stat is wrong by up to 10 ms (ticks). The process CPU clock (clock_getcpuclockid) and the schedstat sum agree with the worker to 0.1 ms. The schedstat sum loses exited threads. CPU of background threads between invocations is not seen by a per-invocation meter (295 ms in the test).
- RLIMIT_AS 2048 MiB and 8 processes: polars hangs (thread start fails). With 64 processes it aborts (arenas and the pyarrow pool use the address space). MALLOC_ARENA_MAX=2, ARROW_DEFAULT_MEMORY_POOL=system and POLARS_MAX_THREADS=2 with 16 processes work (589 MiB, 13 threads). MemoryError recovers. No growth over 1000 invocations.
- Disk guard: a thread fills the disk between invocations. A guard for the life of the worker stops it at the threshold.
- Image: CPython 3.14.8 adds 134 MB on disk, 43.8 MB compressed. The template environment is 952 MB (274 MB compressed), in /data in the design.

Verdict: the 100 ms target holds for the channel. It needs design changes: no SCHED_IDLE and nice 5 for the worker (the cgroup weight, not nice, protects HA Core), fd numbers by argument, the process CPU clock plus idle CPU metering, a thread-aware process limit and a total RSS check, allocator and thread variables, guards for the worker life, mount points in the sandbox root, and a start at app start.
<!-- SECTION:NOTES:END -->
