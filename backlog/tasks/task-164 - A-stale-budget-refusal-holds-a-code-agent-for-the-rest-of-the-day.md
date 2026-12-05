---
id: TASK-164
title: A stale budget refusal holds a code agent for the rest of the day
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-05 23:09'
updated_date: '2026-12-05 23:33'
labels: []
dependencies: []
type: bug
ordinal: 207000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A code agent that a daily budget stopped does not start again while its budget has room. The start gate (agent_left in app.py, Meter.spent_budgets) treats a budget as spent while a refusal of today (budget_holds.needed_pusd) needed more than the rest. A hold changes only on a new budget day or on a new refusal. No turn starts, so no call can refuse again or show that a smaller call fits. Observed live (2026-12-05): two code agents with 8.6 of 20 USD and 27.8 of 50 USD spent stayed held for hours. Their holds came from refusals under the inflated reservation estimate that TASK-163 fixed, so each hold needed more than the whole rest. The cache-expiry compaction uses the same gate, so it cannot shrink the history either.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The holds of the current day do not survive an app restart, so a release that changes the estimate does not inherit old holds.
- [ ] #2 A test reproduces the stuck agent (hold needed > rest, rest > 0) and shows that the turn starts after the fix.
- [ ] #3 docs/design.md and docs/api.md describe the hold rule; a changelog fragment exists.
- [ ] #4 A hold does not keep a code agent from a turn forever while its budget has room: every 30 minutes a silent budget check (no turn, no provider call, no chat message) estimates the next call and clears the hold when it fits.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Confirm the cause in meter.py (spent_budgets, _put_hold, clear_reservations), app.py (agent_left) and code/waker.py (_budget, _budget_ok).
2. meter.py: add HOLD_TTL (30 min). spent_budgets ignores a hold older than HOLD_TTL (from held_at, meter clock). Keep the rest <= 0 rule unchanged.
3. meter.py: clear_reservations deletes all holds (app start).
4. Check the waker tick, the budget-stop outcome (held, BUDGET_PREFIX) and the chat requeue path.
5. Tests: meter (expiry, refusal sets hold again, rest <= 0 still blocks, restart clear) and waker (stuck agent starts a turn after HOLD_TTL).
6. Docs: design.md, api.md, docstrings; changes/TASK-164.md.

Second version (operator decision): no refused retry turn. 7. A silent budget check every HOLD_CHECK_INTERVAL (30 min): estimate the next call of each held code agent with no turn and no provider call; clear the hold when it fits, else store the new estimate. 8. The hold stays in spent_budgets until a check clears it (no repair-issue flap). 9. Plain expiry only where no estimate exists.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Cause confirmed. Meter.spent_budgets counts a budget as spent while a hold of today (budget_holds.needed_pusd) needed more than the rest. _put_hold and clear_reservations delete holds of other days only. The waker (_budget, _budget_ok) starts no turn and no cache-expiry compaction while agent_left is 0. So no call can refuse again, and the hold stays until the next budget day. The live holds came from refusals under the estimate before TASK-163.
Fix (d609323e): HOLD_TTL = 30 min in meter.py. spent_budgets ignores a hold whose held_at is older than HOLD_TTL. A refused retry refreshes held_at (ON CONFLICT path). clear_reservations (app start) deletes all holds. Rest <= 0 unchanged.
Checked: a budget-refused turn is outcome.held (conversation.py), its error has BUDGET_PREFIX, failed_streak skips it, so a chat message is not dropped (test with MAX_REQUEUES + 3 retries). No error wake reason comes from a refused turn. _resume keeps earlier[] bounded by MAX_RESUMES.
Tests: test_providers_budget.py (TTL expiry, refusal sets hold again, rest <= 0 stays spent, start clears all), test_code_wakes.py (stale hold: turn starts after TTL; retry held again; chat survives retries; restart clear), test_operator_turns.py and two TASK-131 waker tests adjusted to stay within HOLD_TTL.

Second version: HOLD_TTL is now HOLD_CHECK_INTERVAL. spent_budgets no longer ignores old holds. The waker tick runs check_holds before the start loop: Meter.due_holds (held_at >= 30 min old, rest > 0), Meter.payers, ConversationRunner.next_call_pusd, Meter.settle_hold (per payer: delete when the largest estimate of the pending code agents fits the rest, else store estimate and time). A running agent keeps its payers' holds until the next tick.
Estimate: MeteredModel.reservation gives (CallSpec, TokenUsage) for every request and for the check; a refusal attaches RefusedRequest (model, messages, settings, params, purpose) to BudgetExceededError. ConversationRunner keeps it in memory for a refused turn request (purpose code_turn) and forgets it after any other turn end. The check prices the same request with the current history plus the newest user prompt of the refused request. Meter.reserve and the check share the fit helper _refused.
Plain expiry at the check: no pending code agent pays from the hold (pipeline or sub-agent refusals), or no refused turn request is known (the refused call was a compaction or sub-agent call).
Tests: test_providers_chat (refusal carries its request; same estimate), test_providers_budget (hold stays until a check, clear, keep with new estimate, no-estimate expiry, no check without rest, start clears), test_code_wakes (live case, still does not fit with chat and MAX_REQUEUES+3 checks, ancestor, installation with two agents, no estimate, no held agent, restart), test_code_cache_compaction (runner capture and estimate equal the refused amount). The TASK-131 and TASK-142 tests use their original times again.
<!-- SECTION:NOTES:END -->
