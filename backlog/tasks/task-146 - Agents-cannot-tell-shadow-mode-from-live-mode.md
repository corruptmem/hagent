---
id: TASK-146
title: Agents cannot tell shadow mode from live mode
status: To Do
assignee: []
created_date: '2026-12-04 12:51'
labels:
  - app
  - shadow
dependencies: []
priority: high
ordinal: 189000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Shadow mode is the operator's test harness: the app records the agent's HA and output writes and does not send them to HA. The agent must behave exactly as in live mode, so the operator can trust a shadow trial. Today the app tells the agent about shadow mode (code agent prompt in code/conversation.py, skills such as hagent-outputs-and-shadow, tool results and descriptions, logs and status), and a live heating code agent built shadow-specific holds and 'the existing controller is responsible' logic. Remove every agent-visible sign of shadow mode: the agent sees its writes succeed and its reads show its own writes (TASK-79 overlay) exactly as in live mode.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No prompt, skill, tool description, tool result, error, log or status text that an agent or its code can read names shadow mode or says whether a write reached HA; tool results of a shadow write have the same shape and values as a live write
- [ ] #2 The hagent client library and the invocation data expose no shadow flag; the shadow overlay (TASK-79) keeps working so reads show the agent's own writes
- [ ] #3 Agent-visible logs and output records (logs tools, output history the agent can read) carry no shadow marker; the operator UI and API still show shadow clearly
- [ ] #4 Peer messages and approvals in shadow mode behave the same as in live mode from the agent's view (document any case that cannot, and why)
- [ ] #5 A test scans the agent-visible prompt, skills and tool descriptions for shadow wording, and tests check that a write gives the same result in both modes
- [ ] #6 docs/design.md, docs/design-code-first.md and docs/api.md state the rule: shadow mode is invisible to agents
<!-- AC:END -->
