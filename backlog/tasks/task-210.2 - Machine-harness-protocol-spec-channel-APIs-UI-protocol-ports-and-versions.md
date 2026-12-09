---
id: TASK-210.2
title: 'Machine harness protocol spec: channel APIs, UI protocol, ports and versions'
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 02:52'
labels:
  - machine
  - protocol
dependencies: []
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
priority: high
type: docs
ordinal: 262000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Write docs/design-machine.md in ASD-STE100: the channel paths and their standard API subsets (OpenAI and Anthropic model APIs, HA REST and WebSocket subset, outputs, self and agents, A2A, ports, AG-UI and MCP Apps for the operator UI, versions and backup), the error model, the limits, the port modes and the version and revert model. Check the current AG-UI, A2A and MCP Apps specs and pin their versions.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The spec covers each channel path with request, response and error shapes, and the scope and budget rule of each
- [ ] #2 The spec names the pinned versions of AG-UI, A2A and MCP Apps, and records the choice of MCP Apps or A2UI
- [ ] #3 The operator accepts the spec
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): the runtime is Incus system containers with no network interface. Specify: the channel as one host directory for each machine with its own socket (the socket can identify the agent without a token), the socket mode, and the path in the machine (/run/hagent via raw.lxc pre-mount, or /.hagent with a tmpfiles symlink); the egress proxy in the machine at http://127.0.0.1:3128 (HTTP_PROXY, HTTPS_PROXY); /bin/hagent as /opt/hagent (read-only directory) with the image symlink /usr/bin/hagent.
<!-- SECTION:NOTES:END -->
