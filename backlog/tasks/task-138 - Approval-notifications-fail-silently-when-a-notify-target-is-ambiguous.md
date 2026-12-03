---
id: TASK-138
title: Approval notifications fail silently when a notify target is ambiguous
status: Done
assignee:
  - '@builder'
created_date: '2026-12-03 00:57'
updated_date: '2026-12-03 01:28'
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
- [x] #1 A delivery problem raises a repair issue and shows in the UI
- [x] #2 Two mobile_app devices with the same name no longer block delivery, or the operator can pick the device
- [x] #3 Tests and docs; CHANGELOG fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Findings: HA mobile_app keys legacy notify targets by registration device_name (push_registrations dict); with two registrations of one name the later-set-up one wins, and the app cannot see which. HA's own mobile_app device action has the same limit. notify.send_message on the per-device notify entity has no data (no buttons, no tag). Webhook IDs are bearer credentials and must not enter the app. So no safe automatic rule exists app-side: keep refusing an ambiguous slug.
2. Notifier: name the colliding devices (name, model, device ID) and the operator remedy in the problem text; keep slugging the registry name (not name_by_user); add Notifier.check(approvers) (resolve without send).
3. ApprovalService: keep the current delivery problems of the installation (latest send/notice/check result); publish an approvals change event (action delivery) on change; check at start/HA connect and on approval settings change.
4. API: GET api/approvals gains delivery_problems; docs/api.md.
5. Link revision 7: hello field approval_delivery and message approval_delivery (problems list); integration raises one repair issue approval_delivery (warning) while the list is not empty, removes it on an empty list; strings/translations; docs/link.md.
6. UI: warning box on the approvals list and a marker on rows with problems.
7. Tests: app (two devices with one name, name_by_user, state/event, API, link), integration tests (tests and tests_ha2611), frontend; changes/TASK-138.md.
8. Report to lead: exact fix needs the integration-side notify command (link seam), not built here.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented (builder):
- Finding: HA mobile_app keys legacy notify targets by the registration device_name (push_registrations dict, later set-up wins). The app cannot see the order or the webhook IDs; HA's own device action has the same limit; notify.send_message on the notify entity carries no data (no buttons, no tag). Webhook IDs are bearer credentials (a fire_event to one forges an action event under that user), so the app must not derive them from sensor unique_ids. No safe automatic rule exists app-side: the notifier keeps refusing an ambiguous slug. AC #2 is met by the operator remedy (remove the stale Mobile App entry, or rename the phone in the Companion app; name_by_user does not help; notify_services can name another phone), not by automatic resolution.
- Notifier: the ambiguous problem names each device (name, model, device ID) and the fix; new Notifier.check (resolve, no send).
- ApprovalService: delivery_problems / known_delivery_problems from the last send (request, operator request, notice) or check; change publishes approvals/delivery. Component checks on HA connect, on approval settings change, and every 300 s while a problem stays.
- API: GET api/approvals has delivery_problems. UI: warning box on the Approvals tab and the waiting requests; row marker 'not delivered'.
- Link revision 7: hello field and message approval_delivery (max 20 problems x 500 chars). Integration raises one repair issue approval_delivery (severity error), problems as code text; empty list and entry removal clear it; hello without the field changes nothing. Shared fixture docs/link-messages.json updated.
- Docs: docs/link.md, docs/api.md; changes/TASK-138.md.
- Tests run (touched only): app test_approvals, test_link, test_chat_approvals, test_changelog (206 passed); integration tests/ (90 passed), tests_ha2611 (20 passed), integration mypy, ruff, app mypy; frontend tsc, eslint, prettier, vitest WaitingForYou + inspect.
- Follow-up for the lead: the exact fix (send to one registration of the approver's HA user) is the integration-side notify command from the link seam (docs/link.md); not built here.

Review follow-up: checks wait for the end of an HA outage and its 2-minute grace (StateCache.wait_current / last_recovery), so an HA start raises no false issue (test with a not-current cache). Row marker: 'not delivered' only with no targets, else 'not delivered to every approver'; chat requests show none. hagent/DOCS.md: new section 'Approval notifications' with the same-name rule and remedy.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Built by an hc builder, independent review (should-fix: import cycle, fixed by the lead), merged into impl2; full check passed. Released in 0.5.37; the repair issue needs the new integration.
<!-- SECTION:FINAL_SUMMARY:END -->
