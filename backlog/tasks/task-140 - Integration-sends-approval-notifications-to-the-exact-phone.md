---
id: TASK-140
title: Integration sends approval notifications to the exact phone
status: To Do
assignee: []
created_date: '2026-12-03 01:28'
updated_date: '2026-12-09 11:11'
labels:
  - waiting-operator
dependencies: []
priority: low
type: feature
ordinal: 183000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Follow-up from TASK-138. The app sends approval notifications through notify.mobile_app_<slug>, which HA keys by the registered device name; two phones with the same name are refused (safe, but needs an operator fix). Inside HA Core the integration can read each mobile_app registration's HA user and webhook ID and send to the exact phone of the approver (notify.mobile_app with a target), including the action buttons. Design: an app-to-integration notify command over the link (docs/link.md already sketches it); the integration resolves the approver's phones by HA user, never by name; no webhook IDs or tokens leave HA Core; the app keeps the current path as a fallback for an older integration.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Approvals reach each phone of the approver by HA user, also when two phones share a name
- [ ] #2 No webhook ID or token leaves HA Core; tests on both HA Core versions
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: TASK-159 removed approvals. The phone path now carries only pin notices. Two phones with the same name are refused safely, so this is low priority.
<!-- SECTION:NOTES:END -->
