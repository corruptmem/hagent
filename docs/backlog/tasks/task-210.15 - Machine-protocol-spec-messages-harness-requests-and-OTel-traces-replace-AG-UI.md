---
id: TASK-210.15
title: >-
  Machine protocol spec: messages, harness requests and OTel traces replace
  AG-UI
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 01:38'
updated_date: '2026-12-25 21:54'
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
- [x] #1 docs/design-machine.md specifies the message routes, the inbox, harness requests and the OTLP endpoint, with request and response shapes and errors
- [x] #2 No section of docs/design-machine.md describes AG-UI as the chat protocol; the agui and mcp port modes are removed or marked as removed
- [x] #3 The operator accepts the spec
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Keep the section numbers of docs/design-machine.md (api.md and code cite them). Replace 5.7 with messages and the inbox; add 5.10 harness requests and 5.11 traces after 5.9 (TASK-210.13 took 5.9).
2. Rewrite section 7 (delivery through the inbox, per router source), 8 (remove agui and mcp modes), 9 (MCP Apps views: later decision), 11 (revert wake as inbox item), 12 (version table: OTLP, GenAI conventions, Pydantic AI, OTel SDK), 13 (records, grouping by trace context), 15 and 3.3 to 3.5.
3. Add section 18: management routes and the chat view (steps, turn hover, cause dividers, composer options, attachments), tagged per build task.
4. api.md: one-line notes at the AG-UI runs, revert wake and views sections only.
5. Changelog fragment, test_changelog, commit, notes, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 operator design decision (design canvas, Machine agent – Chat): the chat shows no reasoning and no tool-call groups. Between outputs it shows one line per step: a short summary that the agent supplies (for example 'Read sensor data from Home Assistant'). On hover the line shows an icon that opens the trace with the full telemetry of that step. So the message interface needs a step/activity item with an agent-written summary, linked to its OTel trace or span ID.

2026-12-10 operator design decision (design canvas, Machine agent – Chat): no turn header (no 'Answer to you', time or price shown by default). Time and cost show on hover of a turn; a click opens the trace of that turn. When the agent wakes for a cause other than an operator message (timer, trigger, schedule, peer, revert), the chat shows a thin divider with the cause in small text after a long gap. So each turn/inbox item needs its cause (and a readable cause text), its time, its cost (from the app's own records) and a link to its trace.

2026-12-10 operator decision: composer options replace the model picker for machine agents. The agent declares message options (generic control types: choice, toggle; key, label, default; choices with value and label), for example a 'Model' tier (Fast/Thorough) and 'Plan only'. The composer draws them and remembers the last values per agent. Each operator message carries options {key: value}; the app checks the values against the declaration and stores them; non-default values show as chips on the message. The agent decides what they mean; hagent enforces nothing about them. Hard limits (allowed models, budget, scope) stay in the definition. No declaration: no controls.

2026-12-10 operator decision: operator messages can carry file attachments. The composer has an attach button; attached files show as chips (name, size, remove) and the sent message shows them. The app stores the files (size limit, content type) and the message lists them as references (id, name, size, content type); the agent fetches the content through the inbox API. Agent messages may carry attachments the same way.

Spec written in docs/design-machine.md (TASK-210.15):
- 5.7 messages, drafts, steps, questions, notices (critical), inbox with lease and ack, composer options (5.7.7), attachments (5.7.8). Build: TASK-210.16.
- 5.10 harness requests (kind ha_scope); the grant maps the request onto tools.ha.scope and inputs.entities, so a read-only entity never becomes controllable. Build: TASK-210.17.
- 5.11 OTLP/HTTP endpoint /otel/v1/traces, limits that drop spans with a 200 partialSuccess, retention, links by trace context. Build: TASK-210.18.
- 3.5 and 5.11.6 default agent and client library. Build: TASK-210.19.
- 7 delivery for each router source; 8 and 9 remove the agui and mcp modes; 18 management routes and the chat view with the operator decisions of 2026-12-10.
- Open decisions D4 to D11 in section 17. D5 widens TASK-210.16 (removal of the MCP Apps view code) if the operator accepts it.
- External facts checked on primary sources: opentelemetry-proto 1.12.0, OTel spec 1.63.0, semantic-conventions-genai 0.1.0, pydantic-ai 2.80.0 (source: no traceparent on model requests, so the default agent injects it with an httpx hook), OTel Python 1.46.1, Logfire 6.2.0, HA Companion critical notices.
- Merged main into the branch: TASK-210.13 section 5.9 stays; the new sections are 5.10 and 5.11.
- Validation: app/tests/test_changelog.py passed (10 tests). Docs only; no code changed.

2026-12-10: AC 2 is met for agui. The mcp port mode stays on purpose (operator decision D5): it serves views only until TASK-210.20. Spec merged to main at 466639c2; waiting for the operator's acceptance (AC 3).

2026-12-10 operator direction (not yet in the spec): hagent mounts one read-only metadata directory into the machine, e.g. /hagent: brief.md, skills/, permissions.json, subscriptions.json, budget.json and the like. The agent decides what to do with it. The default AGENTS.md only points at that directory. Fold this into design-machine.md before TASK-210.16 to 210.19 start. Design canvas: 8 side-panel boards (/status /trace /skills /permissions /subscriptions /outputs /brief /budget) use these paths.

2026-12-25: the operator accepted the spec.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
docs/design-machine.md is the spec of the machine channel: messages and the inbox, harness requests and traces. AG-UI is gone from it. The operator accepted it on 2026-12-25. Later changes, for example the A2UI panels of TASK-270, change the document in their own tasks.
<!-- SECTION:FINAL_SUMMARY:END -->
