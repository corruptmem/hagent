---
id: TASK-210.18
title: 'Machine channel: OpenTelemetry traces from the agent'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 01:39'
updated_date: '2026-12-10 10:51'
labels:
  - machine
  - observability
dependencies:
  - TASK-210.15
parent_task_id: TASK-210
ordinal: 298000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the trace interface of ADR docs/decisions/2026-12-10-split-the-machine-channel-into-messages-harness-requests-and-traces.md as the spec (TASK-210.15) gives it. An OTLP endpoint on the channel takes traces of the agent (tool calls, sub-agents, background work, model steps with the GenAI conventions). The app stores the spans with limits and retention, shows them in the trace view, and links a span to the message or inbox item that started it. The spans are not trusted: cost, budget, audit and security come from the app records only. Consider replacing the Hagent-Run header grouping of TASK-210.9 AC #3 with the trace context.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The agent sends OTLP traces to the channel; the trace view shows the spans in a tree, linked to the message or inbox item (test)
- [ ] #2 Size, rate and retention limits apply; a span past a limit is dropped and counted, never an error for the agent (test)
- [ ] #3 No cost, budget or audit value comes from a span (test)
<!-- AC:END -->
