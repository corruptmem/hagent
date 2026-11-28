---
id: TASK-66.1
title: 'Spike: warm Python worker in the code sandbox'
status: To Do
assignee: []
created_date: '2026-11-28 04:38'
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
