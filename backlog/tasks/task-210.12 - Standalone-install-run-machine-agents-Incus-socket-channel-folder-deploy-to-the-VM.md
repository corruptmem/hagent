---
id: TASK-210.12
title: >-
  Standalone install: run machine agents (Incus socket, channel folder, deploy
  to the VM)
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 00:11'
updated_date: '2026-12-10 00:23'
labels:
  - machine
  - deploy
dependencies: []
parent_task_id: TASK-210
priority: high
ordinal: 292000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The standalone install (deploy/standalone, Podman Quadlet hagent.container) mounts only /var/lib/hagent. The app needs the Incus admin socket (MachineConfig.incus_socket, default /var/lib/incus/unix.socket) and the per-machine channel folders (MachineConfig.channel_dir) to create and talk to machines. No task covered this: all machine tests on the VM ran outside the installed app. The VM image is from 2026-12-09 11:36 UTC, before the TASK-210.4 merge.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 hagent.container and the standalone README give the app the Incus socket and a channel folder that both the app and Incus see at the same path; the README explains the root-level risk (decision D1)
- [ ] #2 The VM install runs a fresh image from main and starts, stops and chats with the default machine agent from the UI
- [ ] #3 A machine agent on the VM makes a metered model call and an in-scope HA read; an out-of-scope call is refused
- [ ] #4 The live HA app install is not touched
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Mount the Incus directory read-only (not the socket file) and the machine directory at host paths in the machine drop-in; order after incus.service.
2. Document the mounts and the D1 risk in the standalone README; test that the drop-in paths agree with MachineConfig.
3. Build from the branch on the VM, install the units, restart; prove the harness, scope checks, stop/start, chat and a metered model call.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Found: a bind of the Incus socket file refuses each connection after a restart of incus.socket (tested on the VM in a probe container). A read-only bind of /var/lib/incus shows the new socket. AppArmor (unix, file) and seccomp allow the connection. Debian has no SELinux.
Changed: the machine drop-in mounts /var/lib/incus read-only with rslave and /var/lib/hagent-machines read-write, each at the host path, and orders the unit after incus.service. The standalone README has the section Machine agents with the D1 risk. test_machine_deploy.py checks the drop-in paths against the MachineConfig defaults.
VM (2026-12-10): image built from the branch, drop-in installed, qgroup timer installed, machine directory made. The harness is available. After a restart of incus.socket the app still reaches Incus. A machine agent runs; its channel socket is at the same host path. From inside the machine: the in-scope entity reads 200; an out-of-scope entity reads 404; the state list holds only the in-scope entity; a service call with level read gives 403 scope_denied. Stop and start work. The export of a version reads the snapshot through the read-only mount.
Open: the VM has no provider key, so the chat and the metered model call wait for a key.
<!-- SECTION:NOTES:END -->
