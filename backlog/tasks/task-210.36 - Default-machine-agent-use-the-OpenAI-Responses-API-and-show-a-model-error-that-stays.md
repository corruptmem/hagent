---
id: TASK-210.36
title: >-
  Default machine agent: use the OpenAI Responses API, and show a model error
  that stays
status: To Do
assignee: []
created_date: '2026-12-10 19:53'
updated_date: '2026-12-10 21:15'
labels:
  - machine
dependencies: []
parent_task_id: TASK-210
priority: high
ordinal: 327000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found on the VM on 2026-12-10. The default agent calls OpenAI models with Chat Completions. Newer OpenAI models (for example gpt-5.6-luna) refuse function tools there: HTTP 400, 'Function tools with reasoning_effort are not supported ... use /v1/responses'. So a machine agent cannot use them. The relay of the channel supports /v1/responses already. A trial with OpenAIResponsesModel (openai_store false) in the test machine worked: an answer, a counted HA read, a changed timer, and 6 of 6 silent ends.
Second problem: with such an error each wake or trigger goes back to the inbox for 600 s and the operator sees nothing. Ten wakes waited, and the chat and the machine screen looked normal.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The default agent uses the Responses API for openai/ models and Chat Completions for the other OpenAI-compatible models (test of both request forms, with tools, a stream and the trace header)
- [ ] #2 No response is stored at the provider, and reasoning continues over the tool calls of a turn and over turns (test)
- [ ] #3 A history from the older API form works after the update, and after a change between an OpenAI, an OpenRouter and an Anthropic model (test)
- [ ] #4 The cost, the cache tokens and the output limit of a Responses call are correct in the app records (test)
- [ ] #5 When model calls of an agent fail with an error that a retry cannot repair, the operator sees the cause in the UI and the chat gets at most one message for one cause (test)
- [ ] #6 The reasoning effort of the chat model reaches the model call in each API form (test)
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 lead: the review found one blocker (an item with paid calls before a refusal repeats without a limit) and 4 findings to fix. A fix round runs. It also adds the reasoning effort and the cost of a cut stream.

2026-12-10 lead, trial of the fix round on the VM test agent with gpt-5.6-luna (agent code in place, app not updated): a timer change 3 of 3 done with one message each; 6 of 6 changes with no work ended in silence; an approval gave the answer. The denial did not run: the daily budget of the test agent ended, and the chat gave the cause. A second review of the fix round runs.
<!-- SECTION:NOTES:END -->
