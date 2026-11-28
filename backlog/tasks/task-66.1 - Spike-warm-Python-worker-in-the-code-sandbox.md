---
id: TASK-66.1
title: 'Spike: warm Python worker in the code sandbox'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-28 04:38'
updated_date: '2026-11-28 10:47'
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
