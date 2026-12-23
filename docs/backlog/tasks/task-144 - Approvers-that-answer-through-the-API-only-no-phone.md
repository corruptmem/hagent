---
id: TASK-144
title: Approvers that answer through the API only (no phone)
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 12:41'
updated_date: '2026-12-04 13:25'
labels:
  - app
  - approvals
dependencies: []
priority: high
ordinal: 187000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator wants an automation user (for example the HA user of an MCP client that the operator runs) to answer approval requests and agent questions through the management API. Today any approver must have a phone: an approver without a notify target or person entity makes a delivery problem and a repair issue (TASK-138). Add a way to mark an approver as API-only: it can answer every request kind through the management API, gets no phone notification, and makes no delivery problem. Human approvers keep their phones; the first valid answer wins as now.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Approval settings can mark an HA user as an API-only approver (validated like approvers: 32-hex user ID, at most once, not the app user)
- [x] #2 An API-only approver can answer questions and approvals through the management API, including chat-channel requests; a phone action from it is not possible because it gets no notification
- [x] #3 No notification is sent to an API-only approver, and it makes no delivery problem or repair issue
- [x] #4 Each answer records which HA user answered, and the UI shows it, so an answer by the automation user is visible to the operator
- [x] #5 Removing the user from the setting stops its answers at once (not_approver), also for pending requests
- [x] #6 docs/api.md, docs/design.md and the settings UI describe and edit the setting; tests cover the answer, the missing notification and delivery problem, and the removal
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Settings: add api_approvers (HA user IDs, each once, not also in approvers, no notify_services entry) to ApprovalSettings, ApprovalsConfig, Approvals and the settings defaults. Old rows without the field read as [].
2. Service: current_approvers = phone approvers + API-only approvers, without the app user (who may answer). phone_approvers = approvers only (who gets a notification). Send, check_delivery and notice use phone_approvers only. A wait request with API approvers does not fail when no phone got it; it waits. An answer from an API-only approver with via != api is not_approver (sync, async, question).
3. Removal: answers check the current lists, so a removed user gets not_approver also for pending requests.
4. App user: filtered at runtime like approvers (app_user outcome); the settings layer cannot know it.
5. UI: Settings per-approver 'API only (no phone)' toggle that hides notify services; Approvals view shows 'Answered by <name>' and a User column of the answers.
6. Docs: api.md (Approval settings, Approval options), design.md, DOCS.md, service docstring; changes/TASK-144.md.
7. Tests: settings validation, service answer paths, notifier gets humans only, no delivery problem, removal, app user.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented on branch task-144.
- Setting: approvals.api_approvers (settings and option section). HA user IDs, each once, none also in approvers, no notify_services entry. Stored rows from before TASK-144 read as []. Each new stored approvals value holds api_approvers (also []).
- The app user is not refused at save: the settings layer cannot see it. The service drops it from both lists at run time, and its answers get app_user (as for approvers).
- The option section drops a repeated api_approvers entry, as it does for approvers. The settings API refuses a repeat.
- Service: current_approvers = phone approvers + API-only approvers (who may answer). phone_approvers (who gets a notification) feeds send, check_delivery and notice. An answer with via != api from an API-only approver gets not_approver (held, chat, async call, question). Each answer checks the lists of that moment, so a removal stops the answers of pending requests.
- Changed rule: with an API-only approver, a held call no longer fails when no phone got the notification. It waits for an API answer up to the time limit. With only API-only approvers the app sends nothing.
- UI: Settings has an 'API only (no phone)' toggle per selected approver; it hides the notify services input. The Approvals list, the approval view and the chat card show the HA user that answered (name, or ID when HA does not list it); the answers table has a User column.
- Docs: api.md (Approvals, list, object, Approval settings, Approval options), design.md, DOCS.md, changes/TASK-144.md.
- Tests: app/tests/test_api_approvers.py (new), test_settings.py, test_settings_reset.py; frontend Settings, help and inspect tests. Touched tests pass; full mise check not run (lead runs it after merge).

Lead: independent review approved, no security defect; added the mixed phone/API-only test and the fail-closed reverse test (0f6ce554), 16/16 pass.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Approval settings gain api_approvers: HA users that answer questions and approvals through the management API only, get no notification and make no delivery problem; answers record the user and the UI shows it. Verified by test_api_approvers, approval and settings tests, and an independent review.
<!-- SECTION:FINAL_SUMMARY:END -->
