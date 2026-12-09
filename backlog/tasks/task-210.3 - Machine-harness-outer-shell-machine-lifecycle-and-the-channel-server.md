---
id: TASK-210.3
title: 'Machine harness: outer shell, machine lifecycle and the channel server'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 05:54'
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
- [x] #1 The harness passes the harness interface tests and runs a machine with the default image
- [x] #2 No app data, key or token is visible inside the machine (test)
- [x] #3 Limits stop a runaway machine without effect on the app (test)
- [x] #4 The machine harness checks its prerequisites at app start (a machine runtime and its storage pool on a standalone install); without them it reports itself unavailable with a reason, binds no runtime, and the UI shows it as unavailable (TASK-208.3)
- [x] #5 A test shows that a machine has no network interface except lo
- [x] #6 A test shows that root in a machine cannot raise its memory, CPU, process or disk limit
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Package hagent_app/machine/: MachineConfig (options section 'machine'), descriptor MACHINE (new_agent_order 0) with the section-14 availability check (app_install, incus_unreachable, incus_access, pool_missing, pool_driver, pool_on_root_disk as a log warning, image_missing, client_missing).
2. Incus client: async REST over the admin UNIX socket (aiohttp), operations wait, error mapping. Outer-shell allowlist of config keys and device types; each instance write passes it; agent input never reaches an instance config.
3. Lifecycle: provision from the image alias (no profiles, so no NIC), pinned isolated idmap base, limits from settings, root disk = limit + image size, channel directory and /opt/hagent devices, TCP 3180 proxy device to the host socket; start, stop, remove; full-disk recovery (grow by the reserve, retry, report); periodic qgroup check.
4. Channel server skeleton: one UNIX socket per machine, identity from the socket, error model of section 4, GET /self; later paths answer 501 in the hagent error shape.
5. /opt/hagent: app writes the hagent stub and env with atomic rename.
6. Surface wiring: MachineComponent binds MachineHarness to the router only when the check passed; router refuses otherwise.
7. Unit tests with a fake Incus API; integration tests (HAGENT_INCUS_TEST=1) for lifecycle, no NIC, limits against root and the channel round trip; run them on the sandbox host.
8. Docs (design.md 6.3, design-machine.md details, install), changelog fragment, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the 208.1 review, before the machine harness sets the feature 'conversation': conversation delivery and state still go to code-harness internals (scheduler _wake, chat/api.py _code_states, chat/component.py _code_turn, link durations and wake blocks). Move them behind the harness interface. Add a lifecycle hook (e.g. Harness.changed(agent, change) from ChangeEvents) for provision/start/stop/remove instead of another feature-gated component. Move the CHAT_SOURCE pre-filter in router _recover into Harness.resumes. Add a result path value for the new harness.

Operator request 2026-12-09: the machine harness is the default of the New agent split button (descriptor field from TASK-208.3); pipeline and code are in its dropdown.

Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): implement the outer shell on the Incus REST API (Debian package incus 6.0 LTS). Profile: no NIC, root disk size, limits.memory, limits.cpu.allowance, limits.processes, security.idmap.isolated=true. Pin security.idmap.base for each machine (the base moved on a restart in the spike and broke socket ownership). Devices: channel directory (disk), /opt/hagent read-only (disk, shift=true), egress proxy device. Storage: btrfs pool on a second virtual disk; add a periodic qgroup consistency check and rescan (the quota did not stop writes while qgroups were inconsistent). Check at start that Incus and the pool exist. Decide the Incus access with the operator (admin socket with a config allowlist, or a restricted project). Document the install.

Operator decisions 2026-12-09: (1) a second virtual disk of 50 GB for the machine pool (operator adds it in Proxmox); (2) the app gets the Incus admin socket with an allowlist of config keys and device types in the outer shell; (3) containers only for now (VM option later). Pool type: lead proposes ZFS on the second disk (hard quotas, fast snapshots, clones for /mnt/broken) after the btrfs qgroup failures of the spike; waits for the operator's OK and a ZFS re-check of quota, snapshot and /mnt/broken.

Spec TASK-210.2 (docs/design-machine.md): add the TCP channel address 127.0.0.1:3180 as a proxy device (bind=instance, listen tcp) that connects to the host socket of the machine; test that a TCP listen proxy device to a host UNIX socket keeps the identity (untested in the spike). Write /opt/hagent/env (section 3.3). Implement the error model of section 4 (x-should-retry: false on surface refusals, 402 for budget_spent). Availability check with the reason codes of section 14. Status values of section 13. Runaway limits of section 6 as machine harness settings. Machine records with audit origin 'machine'.

Pool check on the second disk 2026-12-09 (docs/research/2026-12-09-machine-runtime-spike.md, section 'Pool on the second disk'): btrfs recommended over ZFS and set up as Incus pool 'machines' on the second disk (default profile root). ZFS lost: a revert cannot keep the broken snapshot without a full copy and a host-side mount; DKMS build of 228 s per kernel update; slower cold start. btrfs quota held 5/5 runs plus a parallel stress with consistent qgroups (spike failure not reproduced; keep the periodic check and rescan). New requirement: a full machine cannot start or take a snapshot on either pool (Incus writes backup.yaml into the volume); the outer shell must detect 'disk quota exceeded', grow the root disk by a small reserve (64 MiB worked) and report it. btrfs limit counts the shared image (437 MB); add it to the limit. Loop pool and its file removed; ZFS, DKMS, headers and build tool chain purged; no reboot.

2026-12-09 branch machine-shell (commits 8c655a0f, 9974cb88): built hagent_app/machine/ (descriptor MACHINE order 0 with the section-14 check; Incus client on the admin socket with an allowlist of config keys and device values, checked before any request; lifecycle: no profile and no NIC, pinned idmap base from idmap_base_first, limits from the 'machine' options section, root size = disk + image_size_mib, full-disk reserve set not added, stop judged by state; channel skeleton with identity from the socket, hagent error shape, GET /self, 501 not_supported with x-should-retry false for later paths; /opt/hagent env and hagent stub). Harness.changed(AgentChange) hook from the router change listener drives provision/start/stop/remove. Router now gives the check reason before the unbound-runtime refusal. MachineComponent binds the harness only when the check passed. Frontend: harnesses/machine folder and test; fixture now holds machine (unavailable, app_install).
Evidence: unit tests on a fake Incus API (test_machine_shell, test_machine_channel, test_machine_harness: allowlist refusals send zero requests, lifecycle, reasons); integration tests test_machine_incus.py 9/9 passed as root on the sandbox host (Incus 6.0.4, pool machines, image debian13): os-release, lo only and no route, channel over socket and TCP 3180 (TCP proxy to host UNIX socket works), socket owned by root in the machine and not removable, /opt/hagent read-only, canary token not visible, root cannot raise memory/cpu/pids (host cgroup files unchanged, child cgroup OOM-killed), fork bomb hits pids.max, full disk: write stops, stop errors but stops, start grows by the 64 MiB reserve, idmap base and socket owner kept after restart. Live hagent healthy, UI 200, connections 1 before and after; test machines removed.
Settled: channel path via raw.lxc tmpfs + read-only bind (D1a); qgroup check runs as a host timer (deploy/machine) because the app container has no btrfs tools; the app reads its status file hourly. Incus reports no unpacked image size, so image_size_mib is a setting (512).
Left (task stays In Progress): status values of section 13 and machine state records (audit origin 'machine') for Report; a result path value 'machine' (needs an invocations table rebuild for the CHECK constraint; add with TASK-210.5 when the harness first ends with that path); Feature.CONVERSATION and the conversation refactor notes above (TASK-210.5); Settings 'check again' action; egress_down check (TASK-210.6); /self budget spend, HA entity count, egress and ports (TASK-210.4/210.6); per-harness settings instead of options.json; deploy of the drop-in on the live host (lead), including an AppArmor check of the Incus socket from the app container.

Fix round after review (commits 3782f449 and the next one): B1 test_http_server lists machine; B2 lifecycle test waits for the channel directory (3 of 3 runs under -n 4 pass). S1 idmap_base_first 500,000,000, install lock around base choice and create, range overlap of isolated instances only (a plain container maps the whole root range of 1e9 IDs, tested on the VM), start check refuses a foreign isolated range in the hagent range, optional subuid_file. S2/S3 converge(agent) under one lock per agent for changed, the start reconcile (background task) and invocations. S4 channels/ 0711, machine directory 0700 owned by the idmap base (0700 of host root failed the LXC bind; tested). S5 qgroup script writes quota_off and check_failed. S6 an Incus fault at component start marks the harness incus_unreachable. Nits done: target checks on set_state/delete, full key set on create, security.guestapi=false, upstream_error 502, one open per channel, reserve from the root size, wait timeout named. VM integration run 13 of 13 passed; Incus takes a duplicate pinned base (so the lock is needed).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
machine harness package behind the harness interface: descriptor (new_agent_order 0), availability check, Incus REST client over the admin socket with a config/device allowlist, machine lifecycle (no NIC, isolated pinned idmap above the Incus range, limits from outside, full-disk reserve, image size in the quota, qgroup check with quota_off/check_failed), converge per agent under one lock with reconciliation at start, per-machine channel socket (only the machine's root) and the channel server skeleton (/self, error model, 501 for later paths), /opt/hagent stub. Integration tests 13/13 on the VM against real Incus; live install untouched. Left items moved to 210.4/210.5; deploy to the VM is a lead step.
<!-- SECTION:FINAL_SUMMARY:END -->
