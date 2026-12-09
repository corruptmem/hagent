---
id: TASK-199
title: Chat status names the budget limit that blocks a queued message
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 15:44'
updated_date: '2026-12-09 06:07'
labels:
  - ui
dependencies: []
priority: medium
ordinal: 242000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A chat message to an agent that a daily budget hold blocks shows 'waiting for a turn'. The operator cannot see that a budget blocks it. Seen live on 2026-12-07: a message stayed queued while the agent and the installation daily budgets were spent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 While the agent budget hold blocks the turn, the chat status of a queued message reads 'Waiting for more agent budget'
- [x] #2 While the installation budget hold blocks the turn, it reads 'Waiting for more installation budget' (installation wins when both hold)
- [x] #3 The status shows how much the next call needs and the spent and limit of that budget, and links to the budget setting
- [x] #4 The status returns to the normal text when the hold clears
- [x] #5 Wording is plain human text, not internal terms such as 'hold' or 'held by budget'; frontend and API tests cover both cases
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. App: a budget_wait callback on the code component (bound in app.py from meter.spent_budgets): the budget that blocks a waiting chat message, installation first; an operator message only by the installation budget.
2. Chat API (_code_states) and transcript pending_chat add a 'budget' object (scope, agent_id, needed_usd, spent_usd, budget_usd) to a pending message while a budget blocks it.
3. Frontend: Entries status and the PendingBubble read 'Waiting for more agent budget' / 'Waiting for more installation budget', with needed, spent and limit, and a link to the agent definition or to Settings. Normal text when no budget.
4. Tests: API tests for agent, installation (wins) and cleared; frontend tests for both cases. docs/api.md, changes/TASK-199.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: meter.blocking_budget picks the budget (installation first; an operator message only the installation). SpentBudget.wait_data adds needed_usd. app.py binds budget_wait on the code and chat components. Chat timeline: code_turn.budget on a pending message. Transcript: pending_chat[].budget. UI: BudgetWait.tsx (amounts and link: agent definition of the budget owner, or Settings), Entries status chip and PendingBubble.
No settings model or Settings screen change.
Validation: pytest test_code_chat, test_code_transcript, test_operator_turns, test_providers_budget, test_chat_held, test_chat and the cross-cutting tests pass; npm run check passes (657 tests). Commit 'feat: chat status names the budget ...'.

Fix round (review N1, N2, N3): one timeline read caches the blocking budget per operator flag (ChatComponent.blocking_budget cache). docs/api.md states that spent_usd leaves out open reservations (decision). A comment states that the chat API reads the operator flag from the waker ticket. S2 is recorded as a note on TASK-208.4.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A pending chat message of a code agent names the spent daily budget that blocks it: 'Waiting for more agent budget' or 'Waiting for more installation budget' (installation wins), with the needed, spent and limit amounts and a link to the budget setting. The normal text returns when the budget is free. Verified with API tests (both scopes, operator flag, cleared budget) and frontend tests (both scopes). Left In Progress for the lead to review and merge.
<!-- SECTION:FINAL_SUMMARY:END -->
