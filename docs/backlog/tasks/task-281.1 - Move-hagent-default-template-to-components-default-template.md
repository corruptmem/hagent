---
id: TASK-281.1
title: Move hagent-default-template to components/default-template
status: Done
assignee:
  - '@claude'
created_date: '2026-12-29 06:25'
updated_date: '2026-12-29 07:21'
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
- [x] #1 components/default-template holds agentd, image and playground, and git log shows the old commits
- [x] #2 mise run check includes the lint, the types and the tests of the agent, and stays near its time target
- [x] #3 The image builds from the new folder, and the content test passes; the commit and the version in the image come from this repository
- [x] #4 A workflow builds, tests and publishes the image on a tag of its own, with the same checks as before; no release is made by the move
- [x] #5 An install that uses the built-in default image still finds the release of today
- [x] #6 The contract stays the channel API: the app does not import the agent, and a test proves it
- [x] #7 An ADR replaces the parts of ADR 2026-12-23 and 2026-12-25 that name the separate repository; AGENTS.md, README.md and design-machine.md match
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
components/default-template holds agentd, image and playground, with the 30 commits of the old repository and no tag of it. It includes the room chat and the instructions of TASK-260, which are not released. Landed as 5f9196ca. The full check includes the 394 agent tests and took 122.6 s at the landing. The image builds, and the content test passes. The first GitHub run (52471555608) passed the check, the image build and the Incus boot test, and skipped the release job. Only a tag default-template-v* can publish. The built-in image address is unchanged and still gives v1.1.0. A test proves that the app and the agent do not import each other. ADR 2026-12-29. Two unstable agent tests are fixed (60 of 60 under load). Reviewed by Claude Opus: 0 MUST, 5 SHOULD, all fixed. The old repository is unchanged.
<!-- SECTION:FINAL_SUMMARY:END -->
