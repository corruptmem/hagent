---
id: TASK-210.8
title: Machine default image and default agent
status: To Do
assignee: []
created_date: '2026-12-08 18:07'
updated_date: '2026-12-09 03:08'
labels:
  - machine
dependencies:
  - TASK-210.4
  - TASK-210.5
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
type: feature
ordinal: 268000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the default image: Debian slim, systemd, Python, uv and a systemd unit with a small Pydantic AI agent on the channel model API, AG-UI chat and a shell tool. Ship starter instructions that tell the agent how it can add its own services, timers, web servers and a pure Python handler.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A new machine agent starts, answers the operator in the chat, and runs shell commands in its machine
- [ ] #2 The agent adds its own systemd timer and the timer survives a machine restart (test or recorded check)
- [ ] #3 The image build is reproducible and pinned
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): the images:debian/13 container image has no Python. The image needs: Python, the tmpfiles entry L+ /run/hagent - - - - /.hagent (if the channel uses /.hagent), the symlink /usr/bin/hagent -> /opt/hagent/hagent, and the proxy variables. Pin the base image by fingerprint (auto-update off) or build it with distrobuilder.

Spec TASK-210.2 (docs/design-machine.md, section 3.3): the image loads /opt/hagent/env for every service and login shell (base URLs, dummy keys 'hagent', HTTP(S)_PROXY, NO_PROXY=127.0.0.1,localhost,::1). The default agent serves AG-UI on a declared 'agui' port with Pydantic AI AGUIAdapter (pydantic-ai-slim[ag-ui], pin 2.80.0 or later) and declares it through /ports at start. Ports 3128 and 3180 are reserved.
<!-- SECTION:NOTES:END -->
