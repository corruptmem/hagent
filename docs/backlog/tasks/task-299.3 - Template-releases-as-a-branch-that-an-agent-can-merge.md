---
id: TASK-299.3
title: Template releases as a branch that an agent can merge
status: Done
assignee: []
created_date: '2026-12-31 13:38'
updated_date: '2026-12-31 20:10'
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
- [x] #1 An agent sees the release of the template as a branch of origin and merges it with its own changes
- [x] #2 An agent with no shared history gets a documented first step. After it, later releases merge normally
- [x] #3 The parts outside /srv/agent (service file, tools of the image) are covered or named in the guide
- [x] #4 A rehearsal with an agent of the image v1.2.0 that has own changes proves the update and the way back
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A new release of the default template reaches an existing agent as the branch template/<version> of its origin, with a shared history. The agent merges it, and update.sh applies the parts outside /srv/agent: it checks and saves first, then swaps, and it can go back. A file with own changes stays. hagent changes nothing in the machine. Rehearsed in Incus with an agent of the image v1.2.0: update, way back, a failed package step and a kill in the middle left the same files. One review by another company's model with a last look; 5 MUST, all fixed. Landed as d38d900e. Not live. Offers start with the next image release, which needs the file machine.tar.xz.template.bundle. Not checked: a published bundle, a real download of changed packages, a real model that follows the guide.
<!-- SECTION:FINAL_SUMMARY:END -->
