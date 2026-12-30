---
id: TASK-287
title: 'Machine channel: decision calls for agents'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 00:39'
updated_date: '2026-12-30 01:48'
labels:
  - machine
dependencies: []
priority: high
type: feature
ordinal: 466000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A decision model answers typed questions about some values with probabilities (OpenAI POST /v1/decisions with gpt-6-luna). The app can already call it, but the channel of a machine has no route for it: POST /llm/openai/v1/decisions gives 404. The operator wants agents to use gpt-6-luna for decisions. Approved on 2026-12-30.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An agent can make a decision call through the channel and gets the answer of the provider
- [x] #2 The budget, the allowed models and the effort caps apply as for each other model call, the cost counts for the agent, and a refused call never reaches the provider
- [x] #3 hagent-cli has a command for the route, and the documents and the instructions of the default agent describe it
- [x] #4 The playground supports a decision call with the scripted model and shows it on the page of the model calls
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Landed 683632aa (6801 tests passed). Real check in the playground: hagent-cli model decide with openai/gpt-6-luna gave the probability 0.52, and provider_calls recorded 0.0000166 USD for gpt-6-luna. Known: an error of the connection after a call went out can record 0 USD (older than this task).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Agents can call decision models: POST /llm/openai/v1/decisions and hagent-cli model decide, with budget, allowed models and effort caps. Verified by tests that count the calls to the provider, 23 playground tests, and one real call.
<!-- SECTION:FINAL_SUMMARY:END -->
