---
id: TASK-138
title: Approval notifications fail silently when a notify target is ambiguous
status: To Do
assignee: []
created_date: '2026-12-03 00:57'
labels: []
dependencies: []
priority: high
type: bug
ordinal: 181000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live 2026-12-03: an operator.ask approval recorded problems 'notify.mobile_app_<phone> matches 2 mobile_app devices, not exactly 1' and 'no notify target', and sent nothing. The operator never saw it. Cause: two mobile_app devices with the same name (an old phone left in HA), so the notify service maps to two devices. Fix: (1) a delivery problem of an approval or question (no notify target, ambiguous target, send failure) raises an HA repair issue (and shows in the UI approvals list), not only a field on the request; (2) resolve an ambiguous notify target deterministically where safe (for example the mobile_app device whose notify service name HA registered for that service, or the most recently updated device), or let the approver settings name the device; document the rule; (3) a test with two devices of the same name.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A delivery problem raises a repair issue and shows in the UI
- [ ] #2 Two mobile_app devices with the same name no longer block delivery, or the operator can pick the device
- [ ] #3 Tests and docs; CHANGELOG fragment
<!-- AC:END -->
