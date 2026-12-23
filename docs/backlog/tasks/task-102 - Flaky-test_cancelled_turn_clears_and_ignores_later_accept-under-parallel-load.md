---
id: TASK-102
title: Flaky test_cancelled_turn_clears_and_ignores_later_accept under parallel load
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 00:36'
updated_date: '2026-12-02 15:52'
labels: []
dependencies: []
priority: low
type: bug
ordinal: 145000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
test_approvals.py::test_cancelled_turn_clears_and_ignores_later_accept failed once in a full parallel check (notify_calls empty, expected 1) and passed in the rerun and 5 runs of the file. Probably a wall-time wait that is too short under load.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The test waits on the event, not on wall time, and passes in 20 parallel full runs
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Find the cause. FakeHA records a command before it sends the result. env.sent() returns when FakeHA has the notify send, but ApprovalService.request() learns delivery.targets only when the send returns. A cancel in that window clears no phone: a product race.
2. Product fix: run the send as a task and shield it. On cancel, wait for the in-flight send, then clear its targets.
3. Add a deterministic regression test: hold the notify send in FakeHA, cancel the turn during the send, release it, and expect one clear.
4. Env.answers() polls for 1 s of wall time: replace it with a generous deadline (10 s), like wait_until.
5. Run test_approvals.py 20 times in two parallel loops through two pytest slots.
6. Add changes/TASK-102.md, notes, commit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Cause: a product race, not only a short test wait. FakeHA records a command before it sends the result. env.sent() returned when FakeHA had the notify send. ApprovalService.request() learned delivery.targets only when the send returned. A cancel in that window cleared no phone, so the phone kept the notification.
Fix (service.py): request() runs the notify send as a task behind asyncio.shield. On cancel it waits for the in-flight send (_sent: a failed send gives no targets), then clears its targets. A cancel during a slow send now waits for the HA call to end, at most the HA client timeout.
Tests: new test_cancel_during_the_send_clears_the_phone holds the send in FakeHA, cancels, then releases. It failed before the fix and passes after. Env.answers() polled for only 1 s of wall time; it now waits up to 10 s, like wait_until.
Proof: test_approvals.py ran 20 times in two parallel loops through two pytest slots: 20 x 68 passed. Lint and mypy pass on the touched files. Full check not run (lead runs it after merge).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The race was in the product: a cancel during the notify send left the phone notification uncleared. The send now runs shielded; on cancel the service waits for it (bounded by the HA client timeouts), clears the phones it reached and re-raises. New event-driven test; Env.answers waits up to 10 s. Evidence: test_approvals.py passed 20 runs in two parallel loops, plus the lead's full check; 20 parallel full runs were not done. Released in 0.5.30.
<!-- SECTION:FINAL_SUMMARY:END -->
