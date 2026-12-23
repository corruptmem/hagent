---
id: TASK-261.1
title: Template repository hagent-default-template
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-23 01:36'
updated_date: '2026-12-23 01:37'
labels:
  - machine
dependencies: []
parent_task_id: TASK-261
ordinal: 392000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Put the default agent and the channel library in their own public repository that works as a normal machine template (design-machine section 19). A machine owns its copy after the create: the agent can change it, and takes updates from upstream on purpose.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The repository holds hagent_agent, hagent_machine, their tests, a lock file, a manifest, a setup script and an agent entry
- [ ] #2 The checks of the repository pass with no file from the hagent repository
- [ ] #3 The template needs only Debian packages of the machine image, uv, and the hosts of PyPI
- [ ] #4 The README says how an agent changes its copy and takes an upstream update
- [ ] #5 The repository holds no secret and no private home data
<!-- AC:END -->
