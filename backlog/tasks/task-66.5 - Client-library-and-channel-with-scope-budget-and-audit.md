---
id: TASK-66.5
title: 'Client library and channel with scope, budget and audit'
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 11:39'
labels:
  - code-first
dependencies:
  - TASK-66.4
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 82000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Generate the `hagent` client library from the tool registry and serve its calls over the worker pipes through the tool executor (design section 10). Include `llm.ask` and `llm.decide` through the meter and the guard. The agent ID and invocation ID come from the channel only.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 For each tool, a test proves that an out-of-scope call from Python never reaches HA or the store
- [ ] #3 A call outside an active invocation fails with `no_invocation`; a call that needs approval fails with `approval_required`
- [ ] #4 LLM and decision calls respect the model allowlist, the price limits, the per-invocation call limit and the daily budget
- [ ] #5 The audit log records each call with the origin `code` and the invocation ID
- [ ] #6 A test proves that the sandbox environment holds no HA token, API key, link secret or push secret
- [ ] #7 A test proves that a call from Python to a tool that needs approval fails with `approval_required` and reaches neither HA nor the approval queue
- [ ] #8 The app passes the channel pipes with pass_fds and gives their fd numbers to the bootstrap as an argument (no fixed fd numbers)
- [ ] #9 The app checks the 4-byte frame length against 4 MiB before it reads the body, and stops the worker with frame_size on an oversized frame; a test with a hostile length proves that the app reads no body
<!-- AC:END -->
