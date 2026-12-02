---
id: TASK-86
title: Asynchronous approvals and questions for code agents
status: To Do
assignee: []
created_date: '2026-12-01 01:09'
updated_date: '2026-12-02 02:11'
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
- [ ] #1 A research note in the task lists each built-in considered, what it does, and why it was used or not, with source references
- [ ] #2 A code turn call that needs approval does not block the model: the model continues, and the decision or the result arrives later in the same turn; a test proves the model made another request before the decision
- [ ] #3 The agent can ask the operator a multiple-choice question, and the answer reaches it without blocking; a test covers it
- [ ] #4 A request outlives the end of its turn and an app restart without duplicates, and a later answer reaches the next turn as a wake reason
- [ ] #5 The handler code can file an asynchronous approval request and gets the decision as a later invocation
- [ ] #6 Approval rules, scope checks, shadow mode and the audit log apply unchanged; a test proves a denied call never reaches HA
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator 2026-12-02: requests to the operator (OPERATOR.md and core requests, goal escalation) become asynchronous approvals and ask-the-operator questions; TASK-109 leaves one escalate() helper for this task to swap. Plan ApprovalReviewer (harness) for routine approvals and ToolCallJudge as decided in TASK-109. Next after TASK-109.
<!-- SECTION:NOTES:END -->
