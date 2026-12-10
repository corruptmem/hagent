---
id: TASK-210.15
title: >-
  Machine protocol spec: messages, harness requests and OTel traces replace
  AG-UI
status: To Do
assignee: []
created_date: '2026-12-10 01:38'
updated_date: '2026-12-10 01:53'
labels:
  - machine
  - docs
dependencies: []
parent_task_id: TASK-210
priority: high
ordinal: 295000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Rewrite docs/design-machine.md for ADR docs/decisions/2026-12-10-split-the-machine-channel-into-messages-harness-requests-and-traces.md. Remove AG-UI (sections 5.7, 7, 9, 12 and the agui and mcp port modes) and specify: (1) the message routes and the inbox: message fields (text, in_reply_to, choices, pin, notify with critical, expires_at, started_by), drafts that the agent extends, how the agent reads the inbox (long poll or stream), what goes into the inbox (operator messages and answers, triggers, schedules, wakes, peer messages, revert notices), delivery once, limits; (2) harness requests: the route, the request kinds (first: HA read or service scope), the operator decision and how it changes the scope; (3) the OTLP endpoint: accepted signals, GenAI conventions, size and rate limits, retention, how a span links to a message or inbox item, and that the app records stay the source of cost and audit. Reuse the pin model of ADR 2026-12-02 (TASK-158). Name what the UI shows. MCP Apps views and mid-run input stay out of scope.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 docs/design-machine.md specifies the message routes, the inbox, harness requests and the OTLP endpoint, with request and response shapes and errors
- [ ] #2 No section of docs/design-machine.md describes AG-UI as the chat protocol; the agui and mcp port modes are removed or marked as removed
- [ ] #3 The operator accepts the spec
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 operator design decision (design canvas, Machine agent – Chat): the chat shows no reasoning and no tool-call groups. Between outputs it shows one line per step: a short summary that the agent supplies (for example 'Read sensor data from Home Assistant'). On hover the line shows an icon that opens the trace with the full telemetry of that step. So the message interface needs a step/activity item with an agent-written summary, linked to its OTel trace or span ID.

2026-12-10 operator design decision (design canvas, Machine agent – Chat): no turn header (no 'Answer to you', time or price shown by default). Time and cost show on hover of a turn; a click opens the trace of that turn. When the agent wakes for a cause other than an operator message (timer, trigger, schedule, peer, revert), the chat shows a thin divider with the cause in small text after a long gap. So each turn/inbox item needs its cause (and a readable cause text), its time, its cost (from the app's own records) and a link to its trace.

2026-12-10 operator decision: composer options replace the model picker for machine agents. The agent declares message options (generic control types: choice, toggle; key, label, default; choices with value and label), for example a 'Model' tier (Fast/Thorough) and 'Plan only'. The composer draws them and remembers the last values per agent. Each operator message carries options {key: value}; the app checks the values against the declaration and stores them; non-default values show as chips on the message. The agent decides what they mean; hagent enforces nothing about them. Hard limits (allowed models, budget, scope) stay in the definition. No declaration: no controls.

2026-12-10 operator decision: operator messages can carry file attachments. The composer has an attach button; attached files show as chips (name, size, remove) and the sent message shows them. The app stores the files (size limit, content type) and the message lists them as references (id, name, size, content type); the agent fetches the content through the inbox API. Agent messages may carry attachments the same way.
<!-- SECTION:NOTES:END -->
