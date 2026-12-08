---
id: TASK-210.8
title: Machine default image and default agent
status: To Do
assignee: []
created_date: '2026-12-08 18:07'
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
