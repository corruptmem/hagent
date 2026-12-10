---
id: TASK-210.21
title: >-
  Machine metadata directory: a read-only /hagent directory with the brief,
  skills and permissions
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-10 11:13'
labels:
  - machine
dependencies: []
parent_task_id: TASK-210
priority: high
ordinal: 302000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided on 2026-12-10 that the app gives a machine agent all of its metadata as files, and the agent decides what to do with them. The app mounts a read-only directory /hagent in the machine. It holds brief.md, skills/ (one directory for each attached skill), permissions.json (HA scope, peer agents, egress hosts), subscriptions.json, outputs.json, budget.json and a default AGENTS.md. The default AGENTS.md only points at the directory. The app refreshes the files when the definition changes. Update docs/design-machine.md first (section 3.2 and a new section), then build it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 docs/design-machine.md describes the directory, each file and its format, and when the app refreshes it
- [ ] #2 The machine sees /hagent read-only; a write from the machine fails (test)
- [ ] #3 A change of the brief, skills or scope in the definition shows in /hagent without a restart of the agent, within the refresh bound that the spec gives (test)
- [ ] #4 The default AGENTS.md of a new machine agent points at /hagent and says nothing else that the files already say
- [ ] #5 The default agent of the image reads its brief and skills from /hagent (manual check on the VM, recorded in the notes)
<!-- AC:END -->
