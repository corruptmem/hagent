---
id: TASK-140
title: Integration sends approval notifications to the exact phone
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-03 01:28'
updated_date: '2026-12-18 22:24'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Stopped before implementation (2026-12-09, batch 5). See the implementation notes for the open decisions and a proposed design.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: TASK-159 removed approvals. The phone path now carries only pin notices. Two phones with the same name are refused safely, so this is low priority.

Stopped: bigger than expected, and it needs an operator decision on the link protocol. No code changed.
Findings:
- The link has no request from the app to the integration. All commands go from the integration to the app (docs/link.md, Commands). The integration only reads app messages (agent, credit, database) in runtime.on_message.
- The app cannot see the revision of the integration: the integration sends no hello. So the fallback to the current path for an older integration needs a new handshake. Example: a new integration command 'features' (['notify']) after the hello, which the app stores for the connection.
- Two protocol shapes: (A) a one-way 'notify' message (revision 14) with users, title, message and tag. The integration sends; problems go to the log and an HA repair issue, so the app cannot fall back after a failed send. (B) the first app-to-integration command with an id, a response and a timeout. The app gets the delivery result and can fall back per send, but both link ends need a new pending-request table.
- Safety: notify.mobile_app with no target sends to every registered phone (HA mobile_app notify uses all push registrations when target is empty). The integration must refuse an empty target list and send only to the webhook IDs of config entries whose data user_id is the approver. Webhook IDs stay in HA Core.
- Tests need mobile_app config entries with push registration in pytest-homeassistant-custom-component on HA Core 2026.10.4 and 2026.11.1.
- Value: TASK-159 removed the approvals. Only pin notices (TASK-158) use the phone path, and two phones with one name are refused safely (TASK-138).
Operator decisions needed: shape A or B, the handshake, and whether the task is still worth it for pin notices only.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-12-18 22:24
---
Archived on 2026-12-18 by TASK-255: hagent runs machine agents only. The operator removed the code harness, the pipeline harness and the knowledge stores.
---
<!-- COMMENTS:END -->
