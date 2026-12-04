---
id: TASK-149
title: 'Approval answers use the current approver lists, not the list at creation'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 14:32'
updated_date: '2026-12-04 14:38'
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
- [x] #1 An answer is accepted when the user is in the current approvers or api_approvers (by channel rules: phone answers only from phone approvers, API answers from either), whatever the list at creation
- [x] #2 A user removed from the settings cannot answer any pending request (unchanged)
- [x] #3 The app user is still refused; the chat-channel rule is unchanged
- [x] #4 The UI can_answer flag of each pending request follows the same rule
- [x] #5 Tests: an approver added after a request was created can answer it (held call, async call, question); a removed one cannot; docs updated
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. service._can_answer: drop the stored-list condition; use only current_approvers (api) or phone_approvers (notification); move the chat-channel rule into it.
2. Remove _Waiter.approvers and its check in answer().
3. api.get: can_answer uses only current_approvers.
4. Test: an approver added after creation answers a held call, an async call and a question; can_answer follows. Existing removal tests stay.
5. docs/api.md, docs/design.md, service docstring, changes/TASK-149.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented. _can_answer checks only the current lists: API answers from current_approvers, notification answers from phone_approvers, chat requests only via API (rule moved from answer() into _can_answer; async requests never have channel chat, so no change there). _Waiter.approvers removed. GET can_answer drops record.approvers. New test test_an_approver_added_later_answers_pending_requests (test_api_approvers.py) covers held, async and question requests plus can_answer on GET and list; it fails on the old code. Existing removal and app-user tests unchanged and pass. Ran test_approvals, test_api_approvers, test_chat_approvals, test_code_async_approvals, test_operator_requests, test_changelog: 142 passed. ruff and mypy clean on touched files. Removed the now-unused PLR0912 noqa on answer().

Lead review: _can_answer uses only the current lists; chat channel rule kept; waiter no longer stores approvers; 110 approval tests pass.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Approval answers are judged against the current approver settings only; an approver added later can answer pending requests; removal stays immediate. Verified by new tests in test_api_approvers and the approval suites (110 passed).
<!-- SECTION:FINAL_SUMMARY:END -->
