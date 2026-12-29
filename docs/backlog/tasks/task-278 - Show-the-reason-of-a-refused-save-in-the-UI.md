---
id: TASK-278
title: Show the reason of a refused save in the UI
status: Done
assignee:
  - '@claude'
created_date: '2026-12-29 03:55'
updated_date: '2026-12-29 14:39'
labels:
  - frontend
dependencies: []
type: bug
ordinal: 451000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When the API refuses a change, the UI shows only the general message and code, for example "the agent definition is not valid (definition_invalid)". `ErrorMessage.tsx` ignores the details of the ApiError. The user cannot see that a budget was above the limit of the harness, or which field is wrong.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The error box shows each issue that the API returns, with its field in words that match the form, and the limit if there is one
- [x] #2 An agent budget above the harness budget names both values and says where to raise the harness budget
- [x] #3 Text of the API shows as plain text only; a long list of issues stays readable on a phone
- [x] #4 Tests cover an error with no issue, one issue and several issues
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-29: live since 14:32 UTC (app 6183fc3c on the VM) and 14:35 UTC (integration, link revision 23).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The error box lists each issue of a refused save with the label of the form and the limit. A budget issue shows the exact budget of the agent, the exact limit and a link to the setting. This also holds for a new agent, an approval, a preview and an undo. The API adds ctx (value, limit, kind) to a limit issue and details to grant_problem. Text of the API stays plain text. Verified with web and app tests that use real validator issues, and with Chromium at 360 px. A second model reviewed it in three rounds. The full check passed on the merge e8dabb6b: 5921 app tests, 458 and 316 integration tests, web and hagent-cli. Not deployed.
<!-- SECTION:FINAL_SUMMARY:END -->
