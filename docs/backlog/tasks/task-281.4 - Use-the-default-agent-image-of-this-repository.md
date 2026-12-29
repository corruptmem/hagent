---
id: TASK-281.4
title: Use the default agent image of this repository
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-29 13:57'
updated_date: '2026-12-29 13:59'
labels:
  - machine
dependencies: []
references:
  - docs/decisions/2026-12-29-keep-the-default-agent-with-the-app.md
parent_task_id: TASK-281
priority: high
type: task
ordinal: 458000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator agreed on 2026-12-29 to publish the image of the default agent from this repository (tag default-template-v1.2.0) and then to use it. The app still names the newest release of the old repository, v1.1.0. A new agent gets the new image only after a deployment of the app.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The release default-template-v1.2.0 has the image and its checksum
- [ ] #2 The built-in address of a new machine agent names the image of this release by its tag
- [ ] #3 The documents and the decision name the new address
<!-- AC:END -->
