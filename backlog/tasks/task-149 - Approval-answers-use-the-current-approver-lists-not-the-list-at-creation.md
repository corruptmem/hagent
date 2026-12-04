---
id: TASK-149
title: 'Approval answers use the current approver lists, not the list at creation'
status: To Do
assignee: []
created_date: '2026-12-04 14:32'
labels:
  - app
  - approvals
dependencies: []
priority: high
ordinal: 192000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each approval request stores its approver list at creation, and an answer must come from a user in both that stored list and the current lists. So a user who becomes an approver later (for example an API-only approver added in settings) cannot answer requests that already wait. The operator wants answers judged against the current approver settings only. Removal must still take effect at once.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An answer is accepted when the user is in the current approvers or api_approvers (by channel rules: phone answers only from phone approvers, API answers from either), whatever the list at creation
- [ ] #2 A user removed from the settings cannot answer any pending request (unchanged)
- [ ] #3 The app user is still refused; the chat-channel rule is unchanged
- [ ] #4 The UI can_answer flag of each pending request follows the same rule
- [ ] #5 Tests: an approver added after a request was created can answer it (held call, async call, question); a removed one cannot; docs updated
<!-- AC:END -->
