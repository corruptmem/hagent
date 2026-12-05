---
id: TASK-163
title: Installation budget stop while installation spend is under the limit
status: Done
assignee:
  - '@claude'
created_date: '2026-12-05 18:16'
updated_date: '2026-12-05 18:52'
labels:
  - bug
  - budget
dependencies: []
ordinal: 206000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On 2026-12-05 at 17:28 UTC a conversation turn of a code agent ended with 'budget: BudgetExceededError: daily budget of the installation is spent', although api/inspect/cost later showed about 53 USD spent of the 120 USD installation budget that day. A resume turn started 24 s later, which also looked like a contradiction. Find the cause (reservation size, day boundary, which meter, or a wrong error label) and fix it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The cause is found and written in the task notes with evidence
- [x] #2 A turn stops on the installation budget only when the installation spend plus reservations reaches the limit, and the error names the budget that was really reached
- [x] #3 A test reproduces the false stop and passes after the fix
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Read live evidence (read-only) for turn 629, 630 and 612: reservations, costs, concurrent calls.
2. Find why a chat reservation is about 600 times the real cost (MeteredModel._estimate).
3. Fix the estimate: count only what the provider receives; cap input at the context window.
4. Name the budget, the rest and the needed amount in the refusal.
5. Add a regression test with synthetic history; update chat.py docstring, docs/design.md, changes/TASK-163.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Cause (evidence from the live API, read-only, 2026-12-05):
- The settings history shows installation_daily_budget_usd = 70 USD until 17:29:17 UTC. A person raised it to 120 USD at 17:29:17, 47 s after the stop. So at 17:28:30 the limit was 70 USD, not 120 USD.
- Each request of the stopped turn reserved 16.9 to 17.6 USD. The real cost of each request was about 0.03 USD (about 138,000 input tokens, 94 % cache reads, at 2 USD per million input).
- The refused request needed about 17.7 USD (the first request of the next turn reserved 17.71 USD for the same history). Spend was about 51.9 USD and other open reservations about 0.44 USD. 51.9 + 0.44 + 17.7 > 70: the installation check refused. The label 'installation' was correct.
- The resume turn started at 17:28:54. A cache expiry compaction of another agent freed its reservation at 17:28:51, so the rest of the 70 USD budget again covered the needed 17.71 USD. The resume rule (rest >= needed) worked as designed.
- The stop at 05:38 on the agent budget of 40 USD has the same cause: each request reserved about 15.7 USD for about 0.03 USD of real cost.
- Root cause: MeteredModel._estimate dumped the whole message history. Each ModelRequest keeps its own copy of the instructions (Pydantic AI ModelRequest.instructions). The provider gets only the instructions of the current request (ModelRequestParameters.instruction_parts). So the estimate grew by one copy of the instructions (about 96,000 characters) per request: about 0.065 USD per request, while the real input grew by about 500 tokens.
- Ruled out: leaked reservations, the day boundary, swapped limits after the agent budget change, a wrong error label.

Fix:
- The estimate removes the per-request instructions from the history and counts the current instructions once. The input estimate is at most the context window of the model.
- A refusal gives the spend, the open reservations, the limit and the needed amount.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Cause: MeteredModel._estimate dumped the full message history, which holds one copy of the instructions per request, so long code conversations reserved ~600x their real cost (~17.7 USD per call) and tripped the installation (then 70 USD) and agent budgets. Fix: count the sent instructions once, cap input at the context window, price input at the cache write rate when a prompt cache with a write premium is sent, count output tools and compaction instructions; refusal text gives spend, reservations, limit and need. Verified: new regression tests fail on the old code and pass; review findings fixed; full mise run check on impl2 passed (4721 app, 544 frontend, 135 integration).
<!-- SECTION:FINAL_SUMMARY:END -->
