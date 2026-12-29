---
id: TASK-281.1
title: Move hagent-default-template to components/default-template
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-29 06:25'
labels:
  - machine
  - tooling
dependencies: []
parent_task_id: TASK-281
priority: high
ordinal: 455000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agent, the machine image and the present playground of hagent-default-template move into this repository with their git history. The move takes the branch with the room chat (room-chat) and the instructions of TASK-260, which are not released. The published image and the setting machine.default_image keep working: the built-in address changes only when the operator publishes a release from this repository. The old repository stays as it is until the operator decides.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 components/default-template holds agentd, image and playground, and git log shows the old commits
- [ ] #2 mise run check includes the lint, the types and the tests of the agent, and stays near its time target
- [ ] #3 The image builds from the new folder, and the content test passes; the commit and the version in the image come from this repository
- [ ] #4 A workflow builds, tests and publishes the image on a tag of its own, with the same checks as before; no release is made by the move
- [ ] #5 An install that uses the built-in default image still finds the release of today
- [ ] #6 The contract stays the channel API: the app does not import the agent, and a test proves it
- [ ] #7 An ADR replaces the parts of ADR 2026-12-23 and 2026-12-25 that name the separate repository; AGENTS.md, README.md and design-machine.md match
<!-- AC:END -->
