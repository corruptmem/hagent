---
id: TASK-256
title: 'Machine: one /hagent folder; move /opt/hagent into it'
status: To Do
assignee: []
created_date: '2026-12-19 00:22'
labels:
  - machine
dependencies: []
priority: high
type: feature
ordinal: 385000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided on 2026-12-19 that a machine has one hagent folder: /hagent. It does not follow the Filesystem Hierarchy Standard, on purpose. Today a machine has two app folders: /hagent (the metadata of design-machine section 3.6: brief, skills, permissions, subscriptions, outputs, budget) and /opt/hagent (the env file and a Python stub program, section 3.2). Move the content of /opt/hagent into /hagent: the env file becomes /hagent/env, and the Rust CLI of TASK-257 goes to /hagent/hagent-cli. Remove the /opt/hagent device, the Python stub program (client_dir.PROGRAM) and the /usr/bin/hagent symlink. The image and the update script load /hagent/env for each service and login shell.

Open question for the operator: does the channel socket (/run/hagent/hagent.sock) also move into /hagent? It has its own mount (decision D1), because the app must replace the socket file at a start.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A machine has /hagent/env with the variables of section 3.3, and each service and login shell loads it
- [ ] #2 No machine has an /opt/hagent device; the allowlist refuses one
- [ ] #3 A machine of an older image (env drop-in on /opt/hagent/env) gets the change at its next start or through update-agent.sh, and keeps a working env; a test proves the path
- [ ] #4 The availability check and the file updates of /hagent stay atomic (the .data symlink swap) for the new files
- [ ] #5 design-machine.md sections 3.2, 3.3, 3.5 and 3.6 describe the one folder
<!-- AC:END -->
