---
id: TASK-86
title: Asynchronous approvals and questions for code agents
status: Done
assignee:
  - '@builder-task86'
created_date: '2026-12-01 01:09'
updated_date: '2026-12-02 13:17'
labels:
  - code-first
  - approvals
dependencies:
  - TASK-80
priority: high
ordinal: 129000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request 2026-12-01: approvals and questions must not block a code agent. Research the Pydantic AI and harness built-ins first and use them as far as they fit: HandleDeferredToolCalls (including the resume-token form and wait_for_external_event), DeferredToolRequests/DeferredToolResults, BackgroundTools (note: it reports approval and deferral errors as text, so a background call cannot defer), AskUser, ApprovalReviewer, DenyUnanswered, RunContext.enqueue, StepPersistence. Lead's working design, to confirm or improve with evidence: a call that hagent's approval rules hold becomes a background call whose body files the request in hagent's approval queue, notifies the operator and awaits the decision, so the model keeps working; the result or the denial arrives as the background result. Questions work the same way (a queued multiple-choice question; prefer AskUser's schema). Requests survive the end of a turn and an app restart, keyed by tool-call ID, and an answer that arrives after the turn ended reaches the next turn as a wake reason. ApprovalReviewer may answer low-risk approvals first. The handler code (not a Pydantic AI run) gets a way to file an asynchronous request (through the hagent client library or CLI), with the decision delivered as a later invocation. The 300-second blocking approval wait for code turns goes away.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A research note in the task lists each built-in considered, what it does, and why it was used or not, with source references
- [x] #2 A code turn call that needs approval does not block the model: the model continues, and the decision or the result arrives later in the same turn; a test proves the model made another request before the decision
- [x] #3 The agent can ask the operator a multiple-choice question, and the answer reaches it without blocking; a test covers it
- [x] #4 A request outlives the end of its turn and an app restart without duplicates, and a later answer reaches the next turn as a wake reason
- [x] #5 The handler code can file an asynchronous approval request and gets the decision as a later invocation
- [x] #6 Approval rules, scope checks, shadow mode and the audit log apply unchanged; a test proves a denied call never reaches HA
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Design (from the research note): every call path files the request and returns at once. A decision always becomes a wake reason. WakeInbox (TASK-80.3) delivers it into a running turn before the next model request; else it starts the next turn. Handler code gets an invocation with the new source `operator`.

1. Phase 1: research note in the task notes (AC #1).
2. Phase 2, store and service: a timestamp migration extends `approval_requests` with `mode` (`wait`, `async`), `kind` (`call`, `question`), `origin` (`turn`, `code`), `tool_call_id`, `dedupe_key`, `arguments`, `question`, `answer`, `result`, `run_at`, `delivered_at`. A unique index on pending (agent, dedupe_key). `ApprovalService` gets `file_async` (no wait, no 300-second timeout, a runaway expiry of 30 days), and `answer` applies an async answer with no waiter. Start and stop expire only `wait` rows. A delivery step claims each decided async row once: for an accepted call it re-runs the stored call through `ToolExecutor.execute` (scope, approval rules, recheck, shadow, audit unchanged), stores the result, then files the wake reason (turn origin) or submits an `operator` invocation (code origin), and sets `delivered_at`. A restart re-runs this step for rows that are decided and not delivered; a row whose run started and has no result gets `failed` ("the app stopped during the call").
3. Phase 3, code turns: an async `ApprovalGate` for code turns (`AsyncApprovalGate`): a call that needs approval files an async request keyed by the normalised prepared request and returns `approval_pending` with the request ID. A repeated pending call returns the same ID. The re-run after an accept uses a gate that accepts only the matching request; a different prepared request gets `approval_stale`. A version change of the agent alone does not make the call stale (agents edit `agent.toml` now); the scope check runs against the current definition. Code-origin, shadow and dry-run refusals stay first. The 300-second wait goes away for code turns; the wait gate stays for the rule stage and other callers.
4. Phase 4, questions: a turn tool `ask_operator(question, options?, multi_select?, allow_text?)` (AskUser question shape; free text, or 2-6 options with an optional free-text answer). It files a question and returns at once. The turn prompt lists the open requests of the agent, so the agent does not ask again. A repeated open question returns the same ID.
5. Phase 5, goal: `report_blocked` and `escalate()` go. The goal stall escalation files an operator question. Verifier rules 4 and 5 key on a question that the agent asked in the turn, or an open question after the escalation. An operator answer wake ends an escalation (as `operator_decided`). The goal pause rule stays.
6. Phase 6, handler code: code tool `operator.ask` and `operator.request_call` (file an async approval for one tool call), in `CODE_TOOL_NAMES`, generated into the client library; new invocation kind `operator` in `SOURCE_KINDS` and client types. Out-of-scope safety tests for each new tool. Ordinary approval-needing calls from code keep `approval_required`.
7. Phase 7, API and UI: `POST api/approvals/{id}/answer` takes a question answer (`selected`, `text`); the request object gets the new fields. Requests tab: a "Waiting for you" section first, one-tap option and accept/reject buttons, short text input. Agent list: an attention marker with the count of pending requests. Notification: option buttons for a single-select question with at most 3 options.
8. Docs: docs/api.md, design-code-first (goal tools, approvals, invocation kinds), ADR note, changes/TASK-86.md. Touched tests only through the slot script.

Out of scope, for the lead: ApprovalReviewer (see the note).
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator 2026-12-02: requests to the operator (OPERATOR.md and core requests, goal escalation) become asynchronous approvals and ask-the-operator questions; TASK-109 leaves one escalate() helper for this task to swap. Plan ApprovalReviewer (harness) for routine approvals and ToolCallJudge as decided in TASK-109. Next after TASK-109.

## Research note (AC #1)

Versions: pydantic-ai-slim 2.77.0, pydantic-ai-harness 0.77.0. Paths are under `.venv/lib/python3.14/site-packages/`.

Requirement that decides the design: a request that waits must not hold the turn. Each call path (a direct tool call, `run_code`, a sub-agent, the dynamic workflow) must file the request and return at once. The request must survive the end of the turn and an app restart.

| Built-in | What it does | Used? | Why |
|---|---|---|---|
| `HandleDeferredToolCalls` (two-argument form) | Answers deferred calls inside the run (`pydantic_ai/capabilities/deferred_tool_handler.py:48`). | Kept as now (`refuse_deferred`) | hagent approvals run in the tool executor, not as Pydantic AI deferred calls. The handler only answers in place. |
| `HandleDeferredToolCalls` (resume-token form) and `wait_for_external_event` | The run waits until code resolves a token (`deferred_tool_handler.py:65-74`, `pydantic_ai/external_events.py:223`, `:299`). | No | The wait holds the whole run step. In a run without a durable engine the wait lives only in the process (`external_events.py:11-13`), so it does not survive a restart. |
| `DeferredToolRequests` / `DeferredToolResults` | The run ends with the open calls; a second run resumes with the results. | No | The run ends at the first approval, so the model cannot go on in the same turn (AC #2). |
| `BackgroundTools` | Runs a tool as a task and sends the result as a `BackgroundToolResultPart` later (`pydantic_ai_harness/background_tools/_capability.py:360-439`). | No | It holds the turn: when the model ends while a task is live, `after_node_run` waits for the next outcome (`_capability.py:463-475`), and a pause waits for each live task (`:448-458`). A question that waits a day would hold the turn for a day. `ApprovalRequired` and `CallDeferred` from a background call become failure text (`:405-406`), so a background call cannot defer. `run_code` calls run in the foreground (README "Letting the model decide"). |
| `AskUser` | Tool `ask_user_question`: 1-10 questions, each with 2-6 options; an answerer answers, or `answerer=None` defers with `CallDeferred` (`ask_user/_toolset.py:123`). | Shape only | It blocks (answerer) or defers (no answerer). The model cannot ask for free text (README "Writing an answerer"). hagent uses its limits for the options (`ask_user/_types.py:29-37`: label 50, description 200, question 500, 2-6 options) and adds a free-text question and an optional free-text answer. |
| `ApprovalReviewer` | A second model approves low-risk deferred approvals (`approval_reviewer/_capability.py:204`, `handle_deferred_tool_calls`). | No (follow-up) | It reviews only Pydantic AI deferred approvals. The review method is private (`_review_call`, `:231`). hagent approvals run in the executor. Use needs a decision of the lead: move the approvals of code turns to `ApprovalRequired`, or call a public review API when the harness has one. |
| `DenyUnanswered` | Denies held approvals and unanswered `AskUser` questions in an unattended run (`deny_unanswered/_capability.py:32`). | No | hagent never holds a deferred call: it files the request and the turn goes on. |
| `RunContext.enqueue` | Adds content to the next model request; safe from tools, hooks and other threads (`pydantic_ai/_run_context.py:1162`). | Yes, through `WakeInbox` | hagent already delivers wake reasons into a running turn with it (`code/conversation.py` `WakeInbox`, TASK-80.3). A decision becomes a wake reason, so one path covers "same turn" and "next turn". |
| `StepPersistence` | Snapshots the message history at each step. | No | It does not restore capability state or deduplicate side effects (README "What this capability does not do"). The request state lives in the app database. |

Result: the lead's working design changes in one point. A held call does not become a background call. The call files an asynchronous request in `approval_requests` and returns `approval_pending` with the request ID at once. The decision becomes a wake reason. `WakeInbox` puts it into the running turn before the next model request (same turn), or the wake starts the next turn. After an accept, the app runs the stored call through `ToolExecutor.execute` again, so the scope check, the approval rules, shadow mode and the audit log apply unchanged.

Implementation (phases 2 to 7, commits 75e838e to 36a4f78):

- Store: approval_requests gets mode (wait/async), kind (call/question), origin, dedupe key and the delivery fields (migration 20261202105034_operator_requests). An async request has no settings time limit; it expires after 30 days. App start and stop expire only wait rows.
- Calls of a code turn that need approval file an async request and return approval_pending at once. The delivery (approvals/delivery.py) runs an accepted call one time through ToolExecutor.execute with ToolContext.approved_request, then gives the decision to the agent: a request_decision wake reason (merged in the same transaction that sets delivered_at) or, for the handler code, an invocation with source and kind "operator".
- New tools: operator.ask (turn and handler code) and operator.request_call (handler code only; a turn files by itself). Client library, CLI commands, OperatorInvocation type and frontend tool names updated.
- Goal: report_blocked removed. An open request to the operator is a turn-end state; such a turn still counts as idle. The stall pause escalates as before and files one app question (GoalOperator); its answer resumes the goal; "Resume goal" withdraws it (ApprovalService.withdraw).
- API: POST api/approvals/{id}/answer takes decision "answer" with selected and text for a question. UI: "Waiting for you" at the top of the Requests tab (one-tap options, short text, Decline; Accept/Reject for held calls) and an "N waiting" marker in the agents list.
- Docs: design-code-first 11.6 and the goal rules, docs/api.md (Approvals, goal fields, invocation kinds), ADR 2026-12-02-ask-the-operator-without-blocking-the-agent, changes/TASK-86.md.

Verification (touched tests only, through the slot script):
- AC2: test_code_async_approvals::test_a_held_call_does_not_hold_the_turn (3 model requests; the second sees approval_pending, the third gets the decision in the same turn).
- AC3: test_operator_requests::test_a_question_of_a_turn_returns_at_once, test_question_answer_reaches_the_agent; test_code_conversation::test_an_open_question_ends_later_turns_without_a_repeat.
- AC4: test_operator_requests::test_request_outlives_a_restart_and_is_delivered_once, test_same_call_again_gets_the_same_request, test_recover_delivers_a_decision_from_before, test_call_interrupted_by_a_stop_never_runs_twice.
- AC5: test_operator_requests::test_handler_code_files_a_call_and_gets_the_decision_later; test_code_declarations::test_an_operator_decision_reaches_the_handler_code (real code runtime, OperatorInvocation).
- AC6: test_rejected_call_never_reaches_ha, test_a_shadow_call_files_nothing_and_never_reaches_ha, test_a_plain_code_call_keeps_its_refusal, the operator.request_call out-of-scope cases in test_code_calls, test_changed_call_after_accept_is_stale.
- 20 touched test files: 1117 passed; the only failures are the 2 known sandbox.run failures of impl2. Frontend npm run check: 539 passed. The full mise run check was not run (lead runs it after the merge).

Open points for the lead:
- ApprovalReviewer (harness) is a follow-up: it reviews only deferred approvals in a run, and _review_call is private.
- The file and CLI tools that need approval (tree.*, shell.*) cannot run again after an accept: the main executor does not have them. Today they still refuse with approval_required from code, so nothing is filed for them.
- operator_decided ends a goal escalation only on a question answer (or an old "operator" change request), not on a held-call decision.

Correction to the open point on file and CLI tools: the approval rules of the core cannot name the tree and shell tools yet (design-code-first 11.4), so none of them needs approval today. When a later task lets the rules name them, the delivery must run them with the turn executor, because the main executor does not have them.

Review fixes (f8d5da8): the waker merge rolls back when the delivery mark fails (test_code_wakes::test_an_operator_decision_merges_once_with_its_mark runs the real waker path); operator.request_call refuses a command of a turn; new operator instructions withdraw the stall question. Checked: no untrusted entry point accepts the source operator (LINK_SOURCES, the router test route, replays are dry runs). Open for the lead: shadow agents ask the operator for real (operator.ask runs in shadow, and the stall pause files a question in any mode); a Decline of the stall question also resumes the goal, because each operator_question decision ends the escalation.

Review round 1 fixes (069cf51), lead decisions:
- B1: an accepted call always gets an audit row. A handler request runs again with origin code (approvals/delivery.py replay_context). Test: test_operator_requests::test_an_accepted_handler_knowledge_write_has_its_audit_row.
- S1: at most 50 open async requests per agent (MAX_OPEN_PER_AGENT). Past it: request_limit, no row, no notification. Test: test_open_requests_have_a_runaway_limit.
- S2/S3: only an answer or a Decline of goal.escalation_request resumes the goal. Expiry and other questions do not. Tests: test_code_conversation::test_only_a_decision_of_the_stall_question_ends_the_escalation and the TASK-127 tests.
- S4: a shadow agent files no held call (approval_required, as before). Questions stay real. held_shadow is dropped. Tests: test_code_shadow::test_a_shadow_write_that_needs_approval_is_refused and test_operator_requests::test_a_shadow_call_files_nothing_and_never_reaches_ha.
- D1: the delivery lock stays while callers wait. set_result keeps the first result. Test: test_three_deliveries_run_the_call_once_with_its_result.
- D2: the delivery retries undelivered decisions every 5 minutes (retry_loop). Test: test_a_refused_turn_decision_is_delivered_again.
- The preamble tells the agent to ask once, go on with other work, and never repeat an open question.
Follow-ups:
- The harness ApprovalReviewer can review a request before the operator does.
- N2: notification option buttons for a single-select question with up to 3 options were not built. The operator answers in the Requests tab (two steps).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Code-turn calls that need approval file an asynchronous request and return approval_pending; the decision returns as a wake reason in the running or next turn and an accepted call runs once through the normal executor with an audit row. operator.ask (free text or multiple choice) and operator.request_call (handler code). Durable across turn end and restart, deduplicated, at most 50 open per agent, retried every 5 minutes. report_blocked removed; a stalled goal asks one question, and only its answer or Decline resumes. Shadow agents ask questions for real but file no held calls. Requests tab 'Waiting for you' with one-tap answers; 'N waiting' marker. Two reviews (1 blocking + 4 should-fix, then approve). Full check 4477 + 540 passed. Released in 0.5.26. Follow-ups: ApprovalReviewer as first reviewer; option buttons in phone notifications.
<!-- SECTION:FINAL_SUMMARY:END -->
