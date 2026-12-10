---
id: TASK-210.19
title: >-
  Machine default agent: library for messages, inbox, harness requests and
  traces
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 01:39'
updated_date: '2026-12-10 14:10'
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
