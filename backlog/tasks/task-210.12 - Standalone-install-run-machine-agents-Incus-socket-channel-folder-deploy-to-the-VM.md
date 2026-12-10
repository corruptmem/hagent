---
id: TASK-210.12
title: >-
  Standalone install: run machine agents (Incus socket, channel folder, deploy
  to the VM)
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 00:11'
updated_date: '2026-12-10 00:14'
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
