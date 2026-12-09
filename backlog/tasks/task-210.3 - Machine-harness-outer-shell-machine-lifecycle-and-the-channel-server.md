---
id: TASK-210.3
title: 'Machine harness: outer shell, machine lifecycle and the channel server'
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 03:45'
labels:
  - machine
dependencies:
  - TASK-210.1
  - TASK-210.2
  - TASK-208.1
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
type: feature
ordinal: 263000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Implement the machine harness behind the harness interface: provision, start, stop and remove a machine on the chosen runtime; bind the channel socket and /bin/hagent; memory, CPU and disk limits; no direct network. The channel server routes paths to the surface.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The harness passes the harness interface tests and runs a machine with the default image
- [ ] #2 No app data, key or token is visible inside the machine (test)
- [ ] #3 Limits stop a runaway machine without effect on the app (test)
- [ ] #4 The machine harness checks its prerequisites at app start (a machine runtime and its storage pool on a standalone install); without them it reports itself unavailable with a reason, binds no runtime, and the UI shows it as unavailable (TASK-208.3)
- [ ] #5 A test shows that a machine has no network interface except lo
- [ ] #6 A test shows that root in a machine cannot raise its memory, CPU, process or disk limit
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the 208.1 review, before the machine harness sets the feature 'conversation': conversation delivery and state still go to code-harness internals (scheduler _wake, chat/api.py _code_states, chat/component.py _code_turn, link durations and wake blocks). Move them behind the harness interface. Add a lifecycle hook (e.g. Harness.changed(agent, change) from ChangeEvents) for provision/start/stop/remove instead of another feature-gated component. Move the CHAT_SOURCE pre-filter in router _recover into Harness.resumes. Add a result path value for the new harness.

Operator request 2026-12-09: the machine harness is the default of the New agent split button (descriptor field from TASK-208.3); pipeline and code are in its dropdown.

Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): implement the outer shell on the Incus REST API (Debian package incus 6.0 LTS). Profile: no NIC, root disk size, limits.memory, limits.cpu.allowance, limits.processes, security.idmap.isolated=true. Pin security.idmap.base for each machine (the base moved on a restart in the spike and broke socket ownership). Devices: channel directory (disk), /opt/hagent read-only (disk, shift=true), egress proxy device. Storage: btrfs pool on a second virtual disk; add a periodic qgroup consistency check and rescan (the quota did not stop writes while qgroups were inconsistent). Check at start that Incus and the pool exist. Decide the Incus access with the operator (admin socket with a config allowlist, or a restricted project). Document the install.

Operator decisions 2026-12-09: (1) a second virtual disk of 50 GB for the machine pool (operator adds it in Proxmox); (2) the app gets the Incus admin socket with an allowlist of config keys and device types in the outer shell; (3) containers only for now (VM option later). Pool type: lead proposes ZFS on the second disk (hard quotas, fast snapshots, clones for /mnt/broken) after the btrfs qgroup failures of the spike; waits for the operator's OK and a ZFS re-check of quota, snapshot and /mnt/broken.

Spec TASK-210.2 (docs/design-machine.md): add the TCP channel address 127.0.0.1:3180 as a proxy device (bind=instance, listen tcp) that connects to the host socket of the machine; test that a TCP listen proxy device to a host UNIX socket keeps the identity (untested in the spike). Write /opt/hagent/env (section 3.3). Implement the error model of section 4 (x-should-retry: false on surface refusals, 402 for budget_spent). Availability check with the reason codes of section 14. Status values of section 13. Runaway limits of section 6 as machine harness settings. Machine records with audit origin 'machine'.

Pool check on the second disk 2026-12-09 (docs/research/2026-12-09-machine-runtime-spike.md, section 'Pool on the second disk'): btrfs recommended over ZFS and set up as Incus pool 'machines' on the second disk (default profile root). ZFS lost: a revert cannot keep the broken snapshot without a full copy and a host-side mount; DKMS build of 228 s per kernel update; slower cold start. btrfs quota held 5/5 runs plus a parallel stress with consistent qgroups (spike failure not reproduced; keep the periodic check and rescan). New requirement: a full machine cannot start or take a snapshot on either pool (Incus writes backup.yaml into the volume); the outer shell must detect 'disk quota exceeded', grow the root disk by a small reserve (64 MiB worked) and report it. btrfs limit counts the shared image (437 MB); add it to the limit. Loop pool and its file removed; ZFS, DKMS, headers and build tool chain purged; no reboot.
<!-- SECTION:NOTES:END -->
