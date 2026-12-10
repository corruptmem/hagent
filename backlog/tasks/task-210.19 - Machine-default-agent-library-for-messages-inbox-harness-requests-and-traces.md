---
id: TASK-210.19
title: >-
  Machine default agent: library for messages, inbox, harness requests and
  traces
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 01:39'
updated_date: '2026-12-10 14:17'
labels:
  - machine
dependencies:
  - TASK-210.16
  - TASK-210.17
  - TASK-210.18
parent_task_id: TASK-210
ordinal: 299000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Change the default agent of the machine image for ADR docs/decisions/2026-12-10-split-the-machine-channel-into-messages-harness-requests-and-traces.md. Remove the Pydantic AI AG-UI adapter. Add a small Python library in the image: post a message (and extend a draft), ask a question with choices, read the inbox, make a harness request. Turn on the OTel instrumentation of Pydantic AI to the channel endpoint. Rewrite /etc/hagent-agent/instructions.md: describe these routes, remove the ui and api port modes until TASK-210.6 builds them (an agent tried mode ui on 2026-12-10 and failed). GET /self names the routes. Covers TASK-210.11 (history bound, port declaration retry) where it still applies.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The default agent answers operator messages from its inbox and posts its answers, with no AG-UI code (test)
- [ ] #2 A fresh machine agent, given only its instructions, posts an agent-started message, asks a question with choices and makes an HA scope request correctly (manual check on the VM, recorded in the notes)
- [ ] #3 The instructions name only routes and port modes that exist; GET /self lists the routes
- [ ] #4 The machine image is rebuilt and the VM runs it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Library hagent_machine (machine-agent/src, httpx2, sync): post, draft, step, ask, inbox with ack and result, request_ha_scope, trace_context, ChannelError. Each call sends traceparent from the OTel span, the item context, or the variable TRACEPARENT.
2. Default agent: replace server.py (AG-UI) with a loop. It reads the inbox with a long poll, renews the leases, and handles one chat-lane item at a time. Invocations run beside the chat, each with no chat history, until their deadline.
3. An operator message or answer gets one answer (draft that grows, then final, then ack). A failure posts its cause. A failed item of another kind goes back to the inbox, and Report shows it after 5 attempts. A local list of ended item IDs stops a second answer.
4. Tools: shell (with a one-line summary that becomes the step), post_message, ask_operator, request_ha_scope. The shell gets TRACEPARENT.
5. Each run reads /hagent/brief.md (else operator_instructions of GET /self) and loads /hagent/skills with the Skills capability of pydantic-ai-harness 0.80.0. An untrusted skill gets a lower authority.
6. History bound: TieredCompaction (ClearToolResults, SlidingWindowCompaction) at HAGENT_AGENT_HISTORY_TOKENS. This covers TASK-210.11 AC 1. AC 2 does not apply: the agent declares no port.
7. Traces: OTel SDK, BatchSpanProcessor, OTLP HTTP exporter, instrumentation of Pydantic AI, httpx2 hook with traceparent on model calls.
8. App: GET /self lists the routes from the router of the channel. Tests: each route has a text, and the instructions name only routes and port modes that exist.
9. Image: both packages, unit, defaults, /hagent, /root/AGENTS.md, IMAGE_VERSION 2. Local build with Docker.
10. Tests: machine-agent unit tests with a fake channel; app/tests end-to-end test that runs the real agent process against the real channel, inbox and trace store with a fake provider; live tests back in test_machine_incus.py.
11. Documents: design-machine 3.5, 5.4, 5.11.6, 18.7; changes/TASK-210.19.md; VM steps for AC 2 and AC 4 in the notes.
<!-- SECTION:PLAN:END -->
