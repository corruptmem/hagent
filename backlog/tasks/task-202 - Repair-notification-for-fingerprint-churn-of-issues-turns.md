---
id: TASK-202
title: Repair notification for fingerprint churn of issues turns
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 16:33'
updated_date: '2026-12-09 06:07'
labels: []
dependencies: []
priority: medium
ordinal: 245000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agent code that changes its failure fingerprint after each reload never reaches the repeated-fingerprint repair issue. Since TASK-80.2 and TASK-82.4 removed the daily limits, issues turns can then run every 10 min, bounded only by the cost budget. Found in the TASK-66.8 audit (66.8.1 review N2).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 After N issues turns with a reload and no fall in the failure count, the app raises the repair notification for the agent, also when the fingerprint changes each time
- [x] #2 A test covers a fingerprint that changes on each reload
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. At the start of each issues turn (a turn whose wake has failures), read the latest issues turns of the agent from code_turns within QUIET_RESET: the failure fingerprints of each wake and the reloaded flag.
2. Count the pairs in a row, newest first: the older turn reloaded, the newer turn has at least as many failure fingerprints, and at least one new fingerprint (an unchanged fingerprint is the per-fingerprint rule).
3. At REPAIR_AFTER such pairs, raise the repair notification for the agent: a reserved fingerprint row (CHURN_FINGERPRINT) with blocked_at, through the existing blocked path (link, HA issue count). Each later issues turn refreshes last_at, so the issue clears after QUIET_RESET with no issues turn, or by unblock.
4. Tests: a fingerprint that changes on each reload raises it; a fall in the count does not. Docs: waker docstring, design.md; changes/TASK-202.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built as planned, with no new table and no link or integration change. The churn check derives the run from code_turns (wake failures, reloaded), so it survives a restart. 'Failure count' = the count of failure fingerprints of the issues turn (the occurrence count depends on the pacing and would flap). A pair needs a new fingerprint, so an unchanged fingerprint stays with its own repair count and raises no second issue. The HA issue text still says 'failure classes': the churn row counts as one.
Validation: test_code_wakes (new: churn raises at the 4th issues turn and stays once, fall or no reload raises none, quiet day clears, churn_streak unit test), test_code_component, test_code_turn_tools, test_link, test_operator_turns, test_code_chat and the cross-cutting tests pass.

Fix round (review B1, S1): after an operator clear, _churn keeps the row with no repair issue and counts the streak only over issues turns after failed_turn (_issues_turns min_id). The 4th churn turn after the clear raises the issue again, once (test_the_churn_raises_the_repair_issue_again_after_an_operator_clear). The HA issue text now names repair items, so it fits the churn row and a failure class.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
After three issues turns in a row that reloaded the code and did not reduce the failure fingerprints (and brought a new one), the app raises the HA repair issue for the agent through the reserved fingerprint churn:issues_turns in the blocked list. It clears after 24 hours with no issues turn, or by unblock. Verified with tests for a fingerprint that changes on each reload, a fall, no reload and a quiet day. Left In Progress for the lead to review and merge.
<!-- SECTION:FINAL_SUMMARY:END -->
