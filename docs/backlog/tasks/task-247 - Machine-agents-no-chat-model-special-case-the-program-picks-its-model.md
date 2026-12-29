---
id: TASK-247
title: 'Machine agents: no chat-model special case; the program picks its model'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-13 20:33'
updated_date: '2026-12-29 17:23'
labels:
  - machine
  - frontend
dependencies: []
priority: medium
type: feature
ordinal: 361000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A machine agent's definition has models.chat and reasoning_effort, GET /self has a chat_model block, and the UI has a composer model button and a machine-screen model control. All of this serves only the default agent program (hagent-agent). Other programs in a machine (for example the code-agent runner) get nothing from it. AGENTS.md: no features that serve one use case. Operator decision 2026-12-13: the program in the machine picks its model and effort from its own configuration; the app keeps only the boundary (the allowed models, keys, prices, budget). The default agent already reads HAGENT_AGENT_MODEL from /etc/default/hagent-agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The machine definition has no chat-model field: the allowed models list (with an optional effort cap per model) is the only model setting; a migration or load rule keeps existing machine agents working (their chat model stays in the allowed list)
- [ ] #2 GET /self drops chat_model and gives, for each allowed model, whether the agent can call it now and the cause if not
- [ ] #3 The default agent reads its model and effort from /etc/default/hagent-agent (HAGENT_AGENT_MODEL, HAGENT_AGENT_EFFORT); with no model set it uses the first allowed model; a model or effort that the app refuses gives a clear message in the chat
- [ ] #4 The composer model button and the machine-screen model control are gone; the machine UI shows the allowed models and their state
- [ ] #5 The channel refuses an effort above the cap of the model, and a test proves it
- [ ] #6 design-machine, docs/api.md and the default agent instructions describe the change; code and other harnesses keep models.chat
<!-- AC:END -->
