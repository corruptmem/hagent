---
id: TASK-210.1
title: 'Spike: sandbox runtime for the machine harness on the VM'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 02:58'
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
- [x] #1 A written finding compares the runtimes on start time, idle memory, snapshot and revert time, disk use, isolation and operations cost, with measurements
- [x] #2 The finding recommends one runtime and lists the follow-up changes to the subtasks; no production code
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Survey the VM: OS, kernel, KVM, disk, nftables, Podman networks; record hagent health baseline.
2. Install Incus (Debian 13 package); loop-file btrfs pool; check hagent health.
3. Incus container: Debian trixie, systemd, socket proxy device, /bin/hagent disk device, snapshots + revert + /mnt/broken, limits, network ACL + egress proxy, timings, isolation.
4. Incus VM: same checks; answer proxy-device vs vsock question.
5. microVM: Firecracker or Cloud Hypervisor with the same checks where cheap.
6. Short notes or tests for Podman+systemd and systemd-nspawn.
7. Write docs/research/2026-12-09-machine-runtime-spike.md (ASD-STE100), update subtasks 210.2-210.8 via CLI, clean the VM, commit on machine-spike.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Tested on the sandbox VM: Incus 6.0.4 containers (btrfs and LVM-thin pools) and VMs, Cloud Hypervisor v55.0, systemd-nspawn; Podman on paper. Measurements and recommendation in docs/research/2026-12-09-machine-runtime-spike.md, scripts in docs/research/machine-spike/. Recommendation: Incus unprivileged system containers, no NIC, btrfs pool on a second virtual disk. Follow-ups added as notes to TASK-210.2 to 210.8; TASK-210.6 description and AC #1 updated (panel proxy dropped). VM left with Incus installed, one empty btrfs pool, no networks, images or instances; the losing runtimes and test tools removed. Open operator questions: second disk, Incus access mode, shared kernel, pool type.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Finding: docs/research/2026-12-09-machine-runtime-spike.md. Recommendation: unprivileged Incus system containers (isolated idmap, no NIC, channel/opt-hagent/egress as Incus devices, btrfs pool on a second virtual disk); Incus VMs and Cloud Hypervisor lose on memory and start time; nspawn and Podman lack snapshot, quota and lifecycle support. Measured: cold start 3.4 s, idle 11 MiB anon per machine, snapshot of 2 GiB 0.15 s, revert 2.3 s, limits hold against root, egress via proxy device with an allowlist. Open operator decisions recorded on TASK-210.2/210.3.
<!-- SECTION:FINAL_SUMMARY:END -->
