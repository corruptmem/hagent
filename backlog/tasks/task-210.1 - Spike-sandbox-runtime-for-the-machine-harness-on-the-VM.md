---
id: TASK-210.1
title: 'Spike: sandbox runtime for the machine harness on the VM'
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
labels:
  - machine
  - sandbox
dependencies:
  - TASK-209.1
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
priority: high
type: spike
ordinal: 261000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On the VM, compare a microVM runtime (Firecracker or Cloud Hypervisor, nested virtualisation) and a system container runtime (Podman with systemd, systemd-nspawn or LXC) for one machine per agent: Debian slim with systemd as init, a bind-mounted UNIX socket, snapshot and revert of the root file system, a read-only mount of an old snapshot, cgroup limits for memory, CPU and disk, no direct network.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A written finding compares the runtimes on start time, idle memory, snapshot and revert time, disk use, isolation and operations cost, with measurements
- [ ] #2 The finding recommends one runtime and lists the follow-up changes to the subtasks; no production code
<!-- AC:END -->
