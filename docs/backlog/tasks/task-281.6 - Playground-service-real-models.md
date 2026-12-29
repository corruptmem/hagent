---
id: TASK-281.6
title: 'Playground service: real models'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-29 16:34'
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
- [ ] #1 A new agent on the service uses meta/muse-ember-1.1 with no choice by the person, and answers a chat
- [ ] #2 A decision call of an agent with gpt-6-luna works, and the cost counts
- [ ] #3 The service allows only the models that its settings name
- [ ] #4 The keys come from a private file of the user; they are not in the unit, the journal, the page of the model calls, a machine or the repository
- [ ] #5 The service with no key file uses the scripted model, as before
<!-- AC:END -->
