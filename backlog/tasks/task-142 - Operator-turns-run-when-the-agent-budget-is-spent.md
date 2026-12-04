---
id: TASK-142
title: Operator turns run when the agent budget is spent
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 12:33'
updated_date: '2026-12-04 13:41'
labels:
  - app
  - budget
dependencies: []
priority: high
ordinal: 185000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Code agents now own their budget in agent.toml [core] (TASK-109), so the operator cannot raise a spent daily budget from the UI to talk to the agent. A spent agent budget then blocks the operator's own chat turns, and the operator cannot ask the agent to fix the budget or anything else. Operator-initiated turns (a chat message or other turn that a person starts from the UI or API) must run even when the agent's daily budget is spent. Their cost is still metered, recorded and counted toward the agent's spend. Turns that the agent or the app starts (events, timers, wakes, resumes, fix attempts, sub-agent calls) stay blocked by a spent budget as now.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A chat turn that a person starts runs when the agent's daily budget is spent; each provider call in it is metered and counts toward the agent's spend and the installation spend
- [x] #2 The installation budget still stops an operator turn (it is the operator's own global limit; the operator can raise it in settings)
- [x] #3 Turns started by events, timers, wakes, resumes, fix attempts and the agent itself stay blocked by a spent agent budget, also when they follow an operator turn
- [x] #4 Chat compaction that a person starts follows the same rule
- [x] #5 The budget repair issue and the UI show that the budget is spent, and that operator turns still run; the link status stays honest
- [x] #6 docs/design.md, docs/design-code-first.md and docs/api.md describe the rule; tests cover the operator bypass and the blocked agent-started turns
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Meter: a typed context value OperatorTurn(agent_id) (current_operator). Under it, reserve() skips the budget of that agent and of its ancestors, never the installation budget, and stores no refusal for them. The call is reserved and recorded as before. spent_budgets() stays as is, so the link status and the repair issue stay honest.
2. Code agents (waker): split the budget check by scope. Installation spent: hold all reasons. Only an agent or ancestor budget spent: start a turn with the chat reasons only (chat messages come only from the management UI chat route) and run it under OperatorTurn. deliver() joins only chat reasons into such a turn. Other reasons (events, schedule, errors, resume, goal, request decisions) stay pending. The waker sets the value explicitly at each turn and compaction start (None otherwise), so a following turn never inherits it.
3. Router: a typed InvocationRequest.operator field (persisted in the request JSON). The chat route sets it; router _run sets current_operator from the job explicitly, so follow-ups and sub-agent invocations never inherit it. Pipeline chat turns then bypass the agent budget.
4. Manual compaction (chat compact route) runs under OperatorTurn.
5. UI and repair issue: chat state reason of a running operator turn under a spent budget; integration issue text says operator chat still runs.
6. Docs: design.md, design-code-first.md, api.md, link.md. Tests for each part. changes/TASK-142.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented. Meter: OperatorTurn/current_operator; reserve() skips the agent and ancestor budgets only for spec.agent_id == operator agent; the installation check and its refusal hold stay; spent_budgets unchanged (link status and repair issue stay honest).
Waker: _budget() returns free/operator/held (new WakeParts.operator_left = installation rest only, wired in app.py). In operator mode the turn takes chat reasons only (_take_chat, Wake.take_chat), deliver() joins chat only; other reasons stay pending. _start_turn sets current_operator explicitly per turn, _compact sets None, so nothing inherits it. Chat state of a running operator turn has reason OPERATOR_RUNS; the UI shows it.
Router: typed InvocationRequest.operator (persisted in the request JSON); only the chat route sets it; router _run sets current_operator per job from its request.
Manual compaction (chat compact route) runs under OperatorTurn.
Decisions: Assist, manual review, test invocations and request decisions are no operator turns (documented in design.md section 17). A code.test that an operator turn runs inherits the turn (documented).
Integration: agent_budget_spent text updated in strings.json and translations/en.json.
Tests: app/tests/test_operator_turns.py (meter, waker, request JSON), test_chat.py (chat turn and compaction run as operator turns), test_code_wakes.py (patched _budget instead of _budget_ok), frontend CodeChat.test.tsx. Touched test files pass (342); ruff, mypy, prettier, eslint, tsc clean. Full check not run (lead runs it after merge).

Review follow-up: added a test with the real ConversationRunner (the model requests see OperatorTurn in the turn task) and a router test that a job submitted from an operator context runs with its own request value (a mutation check confirmed both router tests fail without the router line). Checked: InvocationRequest.from_json reads only stored rows, and only the chat route sets operator, so no caller can forge the flag. No budget gate runs before the meter on the pipeline path. help.ts (budget.daily_usd) updated. design-code-first now says the commands and test runs of the turn (run_command, code.test_invoke) inherit the value: they run in the turn task.
Limits: AC4 for code agents: there is no person-started compaction for code agents (Compact now shows for pipeline agents only), so only the pipeline path has it. AC5 for pipeline agents: the UI shows no running note in their chat turns; the repair issue text covers both kinds.

Lead: review B1 (typed flag dropped for code agents) and S1 (background tasks inherited the value) fixed in 95327e5d; re-review approved with no findings. AC4: only pipeline agents have a person-started compaction; AC5: running note in code chat only.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Person-started chat turns run when the agent's daily budget is spent; the typed operator flag goes from the chat route to the stored message, only flagged messages run in that state, background tasks reset it; every call stays metered and the installation budget still applies; the repair issue stays. Verified by test_operator_turns and touched tests, a review and a re-review.
<!-- SECTION:FINAL_SUMMARY:END -->
