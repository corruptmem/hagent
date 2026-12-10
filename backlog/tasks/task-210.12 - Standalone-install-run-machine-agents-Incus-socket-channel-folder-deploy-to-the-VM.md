---
id: TASK-210.12
title: >-
  Standalone install: run machine agents (Incus socket, channel folder, deploy
  to the VM)
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 00:11'
updated_date: '2026-12-10 01:09'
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
- [x] #1 hagent.container with its machine drop-in (deploy/machine/hagent.container.d-machine.conf) and the standalone README give the app the Incus socket and a channel folder that both the app and Incus see at the same path; the README explains the root-level risk (decision D1)
- [ ] #2 The VM install runs a fresh image from main and starts, stops and chats with the default machine agent from the UI
- [x] #3 A machine agent on the VM makes a metered model call and an in-scope HA read; an out-of-scope call is refused
- [x] #4 The live HA app install is not touched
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
Found on the VM: GET /self listed the allowed_models patterns. With the default pattern *, the default agent asked for the model * and each chat failed with model_not_allowed. Fixed: /self lists the catalogue keys that the harness allows for providers with a key, with the chat model of the definition first.
VM (first build): a machine agent runs. From inside the machine: the in-scope entity reads 200; an out-of-scope entity reads 404; the state list holds only the in-scope entity; a service call with level read gives 403 (audit reason indirect_service, origin machine). A chat made 2 metered model calls (0.0014 USD).

Review fixes (2026-12-10):
- S1. The review found the pool read-write in the app container: ro applies only to the top mount of a recursive bind. Podman 5.4.2 rejects rro. Changed: the drop-in mounts /var/lib/incus read-only and not recursive (bind), and the pool /var/lib/incus/storage-pools/machines read-only by itself. No propagation option. The unit has Wants= and After= incus.service, so Incus mounts the pool before the app starts. test_machine_deploy.py checks ro+bind, a separate ro pool mount and no propagation option; the old drop-in fails these checks.
- Proved on the VM (probe container, then the real unit): each of /var/lib/incus, the pool, containers/, containers-snapshots/ and a snapshot rootfs refuses a write. The socket answers 200 after a restart of incus.socket and after a restart of incus. With incus.service and incus.socket stopped and the pool unmounted, a start of hagent alone started Incus, and the container got the btrfs pool. A snapshot made after an Incus restart shows in the container.
- S2. The README now says what happens when Incus stops: the app does not check Incus again. A stop of incus-startup.service while Incus runs (a restart of incus.socket does this) stops each machine (/usr/libexec/incus/shutdown runs incusd shutdown). The app starts a stopped machine again only at the next invocation of its agent (ensure). Restart the app to start each enabled machine at once.
- S3. GET /self has chat_model {key, problem}. The relay gives problem from the key, provider and model checks of a call (no key, not allowed, not known, providers not started). With a problem, models is empty. The default agent uses only chat_model and answers 503 no model with the cause. Tests: test_machine_harness.py, test_machine_models.py, machine-agent tests.
- N1, N2: unit comment corrected; the standalone README says that a host without Incus needs the drop-in removed.
- Report 500: SUMMARY_PATHS had no machine path (KeyError machine). Added machine. The path filter of the API and the manage tool now accept conversation and machine. The report screen shows machine in the chart, legend, row label and the Turns tile. Other queries use path_sql or stored_path; the raw path reads in pipeline/rollback.py and backtest/runner.py read only pipeline agents.
- VM (image of f817d06c): the summary returns 200 with machine counts. A new machine agent was created, stopped, started, got a definition-change version, exported (200, 133 MB) and deleted. The test machine agent answered a chat with the state of sun.sun.
- Open: AC 2 (UI run with an image from main after the merge). The machine image still has the old default agent; it reads models[0], and models is empty when the chat model is not callable, so it does not fall back either.
<!-- SECTION:NOTES:END -->
