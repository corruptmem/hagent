---
id: TASK-256
title: 'Machine: one /hagent folder with ipc/, bin/ and run/'
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-19 00:22'
updated_date: '2026-12-19 01:24'
labels:
  - machine
dependencies: []
priority: high
type: feature
ordinal: 385000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided on 2026-12-19 that a machine has one hagent folder, /hagent. It does not follow the Filesystem Hierarchy Standard, on purpose. The layout:

| Path | Content | Mechanism |
|---|---|---|
| /hagent/ | A plain folder in the image. Root owns it. | The image |
| /hagent/ipc/ | The channel socket hagent.sock. | The read-only bind of the host folder channels/<machine>/ (today at /run/hagent, decision D1). Same owner (the pinned idmap base) and mode 0700. The tmpfs on /run goes. |
| /hagent/bin/ | Tools of the app, first hagent-cli (TASK-257). | One read-only disk device that all machines share (today /opt/hagent). The app writes it at each start with an atomic rename. |
| /hagent/run/ | Runtime configuration data: the metadata of section 3.6 (AGENTS.md, brief.md, skills/, the JSON files) and the env file. | The read-only disk device of each machine (today hagent-meta at /hagent), with the .data symlink swap. |

Remove /opt/hagent, /run/hagent, the Python stub program (client_dir.PROGRAM) and the /usr/bin/hagent symlink. The three mounts are siblings, so no mount covers another. HAGENT_SOCKET becomes /hagent/ipc/hagent.sock; the TCP channel 127.0.0.1:3180 stays. The default agent, hagent_machine, the runner and the image read the new paths.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A new machine has /hagent/ipc/hagent.sock, /hagent/bin/ and /hagent/run/ (with env and the metadata files), all read-only in the machine; a test on Incus proves that root in the machine cannot change them
- [ ] #2 An unrelated host user cannot connect to the socket; the test of TASK-210.3 passes on the new path
- [ ] #3 Each service and login shell loads /hagent/run/env
- [ ] #4 No machine has /opt/hagent or /run/hagent; the allowlist refuses the old devices and mount entries
- [ ] #5 A machine of an older image gets the new layout through update-agent.sh or at its next start, and keeps a working channel and env; a test proves the path
- [ ] #6 The updates of /hagent/bin and /hagent/run stay atomic, and a revert or restore keeps the three mounts
- [ ] #7 design-machine.md sections 3.1 to 3.6 and the default agent instructions describe the layout
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Host side stays: channels/<machine>/ and meta/<machine>/. New shared host folder <root_dir>/bin. The app no longer writes <root_dir>/opt; the old folder stays until all machines move (VM step).
2. allowlist: raw.lxc has one entry, the read-only bind of channels/<machine>/ at hagent/ipc (no tmpfs on /run). Devices hagent-bin (/hagent/bin, shared bin dir) and hagent-run (/hagent/run, meta/<machine>). hagent-opt and hagent-meta become retired: refused for add, allowed for removal.
3. client_dir.py: delete PROGRAM. The app writes /hagent/bin as a set with the .data symlink swap (write_set), first only a README. The env file goes into each run dir with an atomic rename, before each create, start and restore, so it does not depend on the metadata refresh. HAGENT_SOCKET=/hagent/ipc/hagent.sock.
4. lifecycle: a machine of the old layout moves to the new layout at its next start (one PUT with an ETag that checks the whole result) and after a restore. A running old machine is not restarted: it keeps the old layout until its next start. mount_metadata skips a machine of the old layout. remove_device tolerates retired devices in the rest. The start fallback removes both disk devices below /hagent.
5. machine-agent: socket default /hagent/ipc/hagent.sock (probe /run/hagent for an old layout), metadata /hagent/run (fall back to /hagent). instructions.md in STE.
6. Image: /hagent/{ipc,bin,run} in the image; no /opt/hagent, no /usr/bin/hagent; /root/AGENTS.md -> /hagent/run/AGENTS.md; units, drop-in and profile.d load /hagent/run/env. IMAGE_VERSION 11.
7. update-agent-inside.sh: also stage the runner unit, the env drop-in and profile.d; install transitional files that load /opt/hagent/env too, so the order of the app update and the agent update does not matter; repoint the old links only; plan and verify work on both layouts.
8. Tests: allowlist, migration at start, restore of an old snapshot, update-agent on both layouts, machine-agent defaults; Incus tests written, not run.
9. Docs: design-machine 3.1-3.6, deploy/machine/README.md, changes/TASK-256.md. Task notes with VM steps.
<!-- SECTION:PLAN:END -->
