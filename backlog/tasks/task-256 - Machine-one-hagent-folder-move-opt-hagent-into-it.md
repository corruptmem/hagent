---
id: TASK-256
title: 'Machine: one /hagent folder with ipc/, bin/ and run/'
status: To Do
assignee: []
created_date: '2026-12-19 00:22'
updated_date: '2026-12-19 01:15'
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
