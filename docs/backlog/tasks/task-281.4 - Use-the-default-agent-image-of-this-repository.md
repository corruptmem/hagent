---
id: TASK-281.4
title: Use the default agent image of this repository
status: Done
assignee:
  - '@claude'
created_date: '2026-12-29 13:57'
updated_date: '2026-12-29 14:38'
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
- [x] #1 The release default-template-v1.2.0 has the image and its checksum
- [x] #2 The built-in address of a new machine agent names the image of this release by its tag
- [x] #3 The documents and the decision name the new address
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-29: live since 14:32 UTC (app 6183fc3c on the VM) and 14:35 UTC (integration, link revision 23).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A new machine agent starts from the release default-template-v1.2.0 of this repository. The address names the tag, because the latest release can be one of the app. Landed in 4c113cf3. Verified: the workflow of the tag built the image, passed its content and boot tests and published it; the app resolved the live address and hash; the tests use a tagged address; the full check passed (6259 app tests). A deployment brings it to the live install.
<!-- SECTION:FINAL_SUMMARY:END -->
