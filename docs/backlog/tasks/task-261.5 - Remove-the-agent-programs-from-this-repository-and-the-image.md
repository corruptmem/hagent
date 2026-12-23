---
id: TASK-261.5
title: Remove the agent programs from this repository and the image
status: To Do
assignee: []
created_date: '2026-12-23 01:36'
updated_date: '2026-12-23 03:56'
labels:
  - machine
  - cleanup
dependencies:
  - TASK-261.2
  - TASK-261.4
parent_task_id: TASK-261
ordinal: 396000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Remove machine-agent/, client/, the generator of the client library, update-agent.sh, the runner unit, and the app code and documents that serve only them. The machine image keeps systemd, git, uv and python3-venv for templates.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The image holds no agent program and a new machine from the default template works
- [ ] #2 docs/design-machine.md describes the channel API as the only contract with an agent
- [ ] #3 mise run check passes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-23: hagent-default-template no longer has hagent_machine. Remove its mentions here too: design-machine.md, OutsideHour.tsx (the text for calls outside a turn), test_machine_incus.py and the image scripts.

2026-12-23: TASK-264 replaces the machine image of this repository with a published image of the agent repository. deploy/machine/image goes with TASK-264.2, not with this task.
<!-- SECTION:NOTES:END -->
