---
id: TASK-278
title: Show the reason of a refused save in the UI
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-29 03:55'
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
- [ ] #1 The error box shows each issue that the API returns, with its field in words that match the form, and the limit if there is one
- [ ] #2 An agent budget above the harness budget names both values and says where to raise the harness budget
- [ ] #3 Text of the API shows as plain text only; a long list of issues stays readable on a phone
- [ ] #4 Tests cover an error with no issue, one issue and several issues
<!-- AC:END -->
