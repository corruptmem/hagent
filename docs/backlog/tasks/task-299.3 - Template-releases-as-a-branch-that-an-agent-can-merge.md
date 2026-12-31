---
id: TASK-299.3
title: Template releases as a branch that an agent can merge
status: In Progress
assignee: []
created_date: '2026-12-31 13:38'
updated_date: '2026-12-31 18:45'
labels: []
dependencies:
  - TASK-299.1
parent_task_id: TASK-299
priority: medium
ordinal: 558000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An existing agent takes a new version of the default template with git, and keeps its own changes. This replaces most steps of the update by hand.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent sees the release of the template as a branch of origin and merges it with its own changes
- [ ] #2 An agent with no shared history gets a documented first step. After it, later releases merge normally
- [ ] #3 The parts outside /srv/agent (service file, tools of the image) are covered or named in the guide
- [ ] #4 A rehearsal with an agent of the image v1.2.0 that has own changes proves the update and the way back
<!-- AC:END -->
