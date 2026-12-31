---
id: TASK-210.37
title: >-
  Default machine agent: use the prompt cache for Anthropic models, and keep it
  between the kinds of turn
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 21:15'
updated_date: '2026-12-31 02:56'
labels: []
dependencies: []
parent_task_id: TASK-210
priority: medium
ordinal: 329000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Measured on the VM on 2026-12-10 with gpt-5.6-luna and a history of about 48,000 tokens. The first call after a change between a chat turn and a background turn reads nothing from the cache, because the two kinds have different tools before the history. Such a call costs about 0.012 USD; a call with the cache costs about 0.001 USD. A change of the brief has the same effect. TASK-210.34 accepted this cost for a model at 0.25 USD for 1 million tokens. But the default agent sets no cache marks for Anthropic, so each call of an Anthropic model pays the full price of the history: at 3 USD for 1 million tokens, 48,000 tokens cost about 0.14 USD for each call.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The default agent sets the cache marks of Anthropic models with the built-in settings of Pydantic AI, and the second call of a turn reads the history from the cache (test of the request)
- [x] #2 A chat turn after a background turn has the same start of the prompt, or the design states with numbers why it does not (test or measurement)
- [x] #3 The app records show the cache tokens of both providers for the turns of the default agent
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Agent, marks: the Anthropic model of build_model gets the unified cache setting of Pydantic AI (marks after the tools, after the instructions and on the last block; 3 of 4). Only for Anthropic, so a request of an OpenAI model stays the same. The lifetime is a setting of the agent. An invocation gets 5 minutes, because it has no history.
2. Agent, one tool list: a chat turn and a background turn send the same tools in the same order. post_message refuses in a background turn and tell_operator refuses in a reply turn. No refused call reaches the channel.
3. Agent, same bytes: the saved prompt keeps the form that the request had (OpenAI and OpenRouter get another form now). The starter instructions come before the brief. Measure the other causes (brief, skills, compaction, time) with recorded requests.
4. App: the JSON step of a model call reads the cache marks and their longest lifetime. The relay gives the lifetime to the meter, so the reservation counts a cold cache as writes. The record prices 5 minute and 1 hour writes of one reply at their own rates. Also the cache options of OpenAI models.
5. Tests: the fake provider keeps a prompt cache by the marks, so the tests read the cache tokens. Relay tests for marks, reservation and record.
6. Numbers for the lifetime, docs (3.5, 5.1, 18.7), changes/TASK-210.37.md, IMAGE_VERSION 6, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (2026-12-11, branch machine-cache):
- The agent uses the setting `cache` of Pydantic AI for Anthropic models. It gives 3 marks. The default lifetime is 1 hour. An invocation uses 5 minutes. `HAGENT_AGENT_CACHE` changes it.
- Each turn of the chat has the same tools in the same order. `post_message` refuses in a quiet turn, `tell_operator` refuses in a reply turn. The brief comes after the starter instructions. The history keeps each prompt in the form of its first call.
- The relay gives the cache lifetime to the meter. The reservation counts a cold cache as writes. The record prices writes of 5 minutes and 1 hour at their own rates. A cut Anthropic stream uses the input that its start names.
- The image version is 6.
- Not decided here: with Claude Opus 5.5 and a full history, the reservation (about 0.54 USD) is above the default daily budget of 0.50 USD. docs/design-machine.md section 18.7 gives the numbers.
- Open: a check on the VM with a real Anthropic model.

Second round (2026-12-11): a call with cache marks that does not fit the rest of a budget runs with marks for 5 minutes, and then with no marks. The channel changes the marks before it sends, so the agent sends one request. No hold and no problem come from the check. The new agent also works with the app of main (tested one time with the real code; a test keeps the case).

2026-12-11 lead: merged (1c649712), full check PASS, released on the VM with agent image 6. Measured on the VM with gpt-5.6-luna and about 48,000 tokens: the first call after a change between a background turn and a chat turn reads 47,600 to 48,300 tokens from the cache and costs 0.001 USD (0.012 USD before). Open: the same measurement with a Claude model. The VM has no Anthropic key; the operator must add one.

2026-12-25 backlog review: all criteria are checked. The task stays open for the measurement with a Claude model. It waits for an Anthropic key on the VM, not for live data, so the label observing is removed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
All criteria are proven. The extra measurement with a Claude model did not run: the VM has no Anthropic key.
<!-- SECTION:FINAL_SUMMARY:END -->
