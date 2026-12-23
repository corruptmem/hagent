---
id: TASK-164
title: A stale budget refusal holds a code agent for the rest of the day
status: Done
assignee:
  - '@claude'
created_date: '2026-12-05 23:09'
updated_date: '2026-12-06 00:16'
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
- [x] #1 The holds of the current day do not survive an app restart, so a release that changes the estimate does not inherit old holds.
- [x] #2 A test reproduces the stuck agent (hold needed > rest, rest > 0) and shows that the turn starts after the fix.
- [x] #3 docs/design.md and docs/api.md describe the hold rule; a changelog fragment exists.
- [x] #4 A hold does not keep a code agent from a turn forever while its budget has room: every 30 minutes a silent budget check (no turn, no provider call, no chat message) estimates the next call and clears the hold when it fits.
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

Third version (review of f6a9e3d1, lead decisions): 10. Keep the request shapes of the newest turn of each code agent from every turn that sends a request (ok, refused, operator), and a first-request compaction summary shape (B1, S1, S3). 11. Price with the model of the next turn (first_model of the pending wake, else the definition); drop the shapes on a definition change of model, settings, tools or instructions and on a delete (S2). 12. Largest known estimate per hold; an agent with no shape does not end a hold that a known estimate keeps; only unknown agents: plain expiry; held agents with no pending wake: keep as is (N2). 13. settle_hold compare and set on held_at (N1). 14. 10 % margin in the waker (N5). 15. Include system prompt parts in the stand-in prompt (N4).

Fourth version (re-review of 1ea27c97, lead decisions): 16. A shared hold clears only when the sum of the known estimates of its ready agents fits the rest (S1); a pending agent that another spent budget stops (no rest, a hold not due, a hold this check keeps) does not count; agent holds settle before ancestor and installation holds. 17. Kept shapes hold only the prompt request (turn) or no messages (summary) (S2). 18. With only a summary shape, a plain stand-in turn request (N1). 19. Classify first, estimate only for holds that can settle (N3). 20. Reset current_shapes in _track and _spawn; _TurnShapes ignores requests of another agent (N5). 21. _SHAPE_EXCLUDED and a test that each definition field is decided (N4). N2 and N6 stay as they are.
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

Third version: RefusedRequest and BudgetExceededError.request removed. MeteredModel._call gives a RequestShape (model, messages, settings, params, compaction instructions, purpose) to the recorder of chat.current_shapes before it reserves. ConversationRunner.__call__ sets a _TurnShapes recorder: first code_turn request of the turn, and a code_compaction request only when it is the first request. _keep_shapes keeps the newest shapes per agent with the key of the definition parts (models, capabilities, tools, instructions, operator_instructions, skills, library_skills); a turn that gives no shape keeps the older one. next_call_pusd(agent, model): drops on a key change; reprices with the chat model of the next turn when the ref differs; above the compaction limit (estimate_context_tokens of the harness against _limit) the estimate is summary call + turn request with input capped at the limit. forget() on an agent delete (component). Waker.check_holds walks the enabled code agents: busy keeps; known estimates (with NEXT_CALL_MARGIN_PERCENT = 10) decide by the largest; only unknown pending agents: expiry; only idle agents: keep as is; no code agent: expiry. Meter.due_holds returns DueHold (payer, held_at); settle_hold(hold, needed) is a compare and set and returns None when a newer refusal changed the hold. N4: the code agent sends its instructions and the capability instructions through instruction_parts; SystemPromptParts appear only in the history (legacy reminders and code mode), and the stand-in prompt keeps them too. Tests: test_code_wakes (fake estimator knows an agent only after a turn or seen(); B1, N1 race, N2, no code agent, model choice passed), test_code_cache_compaction (real runner: refused and ok turn shapes, agent with no turn gives None, forget, S2 both ways, definition change, S1 refused native compaction summary), test_providers_budget (compare and set), test_providers_chat (recorder). 398 touched tests pass.

Fourth version: Waker.check_holds classifies the code agents of the due holds first (_hold_payers: busy, idle, pending; a pending agent with a spent budget that is not a due hold counts as idle), then settles the holds deepest first (agent, ancestors, installation). Per hold: busy keeps and stops its agents for the wider holds; no ready agent keeps; else the ready agents are estimated once each and needed = sum of the known estimates (None for unknown only or no agent: expiry). A hold that is not cleared stops its ready agents for the wider holds. BudgetHolds protocol has spent_budgets. _TurnShapes(agent_id) ignores a shape whose agent_id (MeteredModel.agent_id, RequestShape.agent_id) differs, and keeps the turn shape with messages=[prompt] and the summary shape with messages=[]. _price: with no turn shape a plain RequestShape on the metered chat model (no tools, settings, instructions) goes through the same limit branch. component._track and runtime._spawn reset current_shapes. _SHAPE_EXCLUDED lists the definition fields that do not change the first request; the key itself is unchanged. Left as they are (lead decision): N2 (the summary model of the estimate ignores supports_native_compaction of the chat model) and N6 (a model choice that is not usable logs a warning at each check). Tests: test_code_wakes (sum keeps a shared hold, agent stopped by another budget does not count, agent hold settles before installation hold, no estimate for a busy or idle-only hold, renamed sum test), test_code_cache_compaction (summary-only estimate, kept shape holds no history, shape key decides each field, recorder ignores another agent). Touched tests pass.

Lead: merged fb084ed9; startup fix (lazy meter holds adapter in app.py) after the first full check failed on app start. Full check passed: 4759 app, 562 frontend, 135 integration tests.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A stored budget refusal no longer holds a code agent for the rest of the day. Every 30 minutes a silent check estimates the next call of each held agent from its recorded request shape (same reservation helper, current history, next-turn model, compaction summary when due, 10 % margin) and clears a hold when the sum of the ready agents' estimates fits the rest; no turn, no provider call, no chat change. App start clears all holds. Two review rounds; full check passed.
<!-- SECTION:FINAL_SUMMARY:END -->
