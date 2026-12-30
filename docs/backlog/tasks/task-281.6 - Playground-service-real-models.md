---
id: TASK-281.6
title: 'Playground service: real models'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-29 16:34'
updated_date: '2026-12-30 01:48'
labels:
  - machine
  - tooling
dependencies: []
parent_task_id: TASK-281
priority: high
type: feature
ordinal: 464000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided on 2026-12-29: the playground service uses real models. Agents think with meta/muse-ember-1.1 through OpenRouter, and decision calls (POST /v1/decisions) use gpt-6-luna of OpenAI. The operator knows that each device of the private network can then spend money, up to the daily budgets. No limit was named, so the defaults of hagent apply (0.50 USD for each agent, 5 USD in total).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A new agent on the service uses meta/muse-ember-1.1 with no choice by the person, and answers a chat
- [x] #2 A decision call of an agent with gpt-6-luna works, and the cost counts
- [x] #3 The service allows only the models that its settings name
- [x] #4 The keys come from a private file of the user; they are not in the unit, the journal, the page of the model calls, a machine or the repository
- [x] #5 The service with no key file uses the scripted model, as before
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Landed 29e6e774 (2026-12-29). The service still runs the scripted model: it needs the private key file and an update. AC 1 waits for a chat with the real key. AC 2 is open: the channel of a machine has no route for decision calls (POST /llm/openai/v1/decisions gives 404); an agent can call gpt-6-luna as a normal model. Known limits: the budgets are no hard limit, because each device of the private network can raise them and each start sets the count to zero, so use keys with a credit limit; a provider that repeats the key in a stream shows it to the machine.

2026-12-30: the service runs 393ff300 with the real keys (the operator says that both keys have a limit). A new agent used meta/muse-ember-1.1 with no choice and answered a chat; the page of the model calls names only this model. AC 2 waits for TASK-287.

AC 2: closed by TASK-287, one real decision call on the service at 683632aa.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The playground service uses meta/muse-ember-1.1 for agents and gpt-6-luna for decisions, with keys from a private file. Verified with one real chat and one real decision call; both costs counted.
<!-- SECTION:FINAL_SUMMARY:END -->
