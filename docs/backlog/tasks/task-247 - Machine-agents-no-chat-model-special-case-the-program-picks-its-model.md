---
id: TASK-247
title: 'Machine agents: no chat-model special case; the program picks its model'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-13 20:33'
updated_date: '2026-12-30 03:07'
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
- [x] #1 The machine definition has no chat-model field: the allowed models list (with an optional effort cap per model) is the only model setting; a migration or load rule keeps existing machine agents working (their chat model stays in the allowed list)
- [ ] #2 GET /self drops chat_model and gives, for each allowed model, whether the agent can call it now and the cause if not
- [x] #3 The default agent reads its model and effort from /etc/default/hagent-agent (HAGENT_AGENT_MODEL, HAGENT_AGENT_EFFORT); with no model set it uses the first allowed model; a model or effort that the app refuses gives a clear message in the chat
- [x] #4 The composer model button and the machine-screen model control are gone; the machine UI shows the allowed models and their state
- [x] #5 The channel refuses an effort above the cap of the model, and a test proves it
- [x] #6 design-machine, docs/api.md and the default agent instructions describe the change; code and other harnesses keep models.chat
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Landed 5f223417 (2026-12-29). The names of the present agent are AGENTD_MODEL and AGENTD_EFFORT in /srv/agent/settings.env. Criterion 2 is open on purpose: GET /self has the new list allowed_models, but keeps chat_model and models, because the programs of the live machines Climate and Occupancy and the older images read them. The fields can go when both agents read their own setting. A rollback of the app needs the file storage/revert/20261229173537_machine_legacy_models.sql first, else the old app lists no agents. Only the API sets caps; a wrong key in a cap gives no error and limits nothing. openai/gpt-5-mini is still the built-in first offer; Pydantic AI lists its retirement as 2026-12-11 (not checked with OpenAI).

Live since 2026-12-30 00:59 UTC. Side effect found after the deployment: allowed_models made the text of hagent-cli self get about 200 KB on the live machines, so an agent saw only its end. Fixed in 683632aa (docs/changes/TASK-247-2.md), not live yet.

The short self get is live since 2026-12-30 03:06 UTC.
<!-- SECTION:NOTES:END -->
