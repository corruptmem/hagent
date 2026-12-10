---
id: TASK-210.36
title: >-
  Default machine agent: use the OpenAI Responses API, and show a model error
  that stays
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 19:53'
updated_date: '2026-12-10 20:53'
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
- [x] #1 The default agent uses the Responses API for openai/ models and Chat Completions for the other OpenAI-compatible models (test of both request forms, with tools, a stream and the trace header)
- [x] #2 No response is stored at the provider, and reasoning continues over the tool calls of a turn and over turns (test)
- [x] #3 A history from the older API form works after the update, and after a change between an OpenAI, an OpenRouter and an Anthropic model (test)
- [ ] #4 The cost, the cache tokens and the output limit of a Responses call are correct in the app records (test)
- [x] #5 When model calls of an agent fail with an error that a retry cannot repair, the operator sees the cause in the UI and the chat gets at most one message for one cause (test)
- [ ] #6 The reasoning effort of the chat model reaches the model call in each API form (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Agent models: an openai/ key uses OpenAIResponsesModel with openai_store false. The model gets the ID without the prefix openai/. With the prefix, Pydantic AI finds no model profile and asks for no encrypted reasoning. The channel sends an ID without a prefix to OpenAI. Each other key keeps its API form.
2. Agent worker: an error that a retry cannot repair (HTTP 400, 401, 403, 404, 413, 422, and the 502 of the channel for a refused key) makes the quiet items wait in the agent, as a spent budget does. The wait ends when the budget or the model changes, when a reply turn works, or after 600 s. An item that fails again after another turn worked goes back to the inbox, so the app marks it as failed after 5 attempts.
3. App: the new route GET api/agents/{id}/machine/problems gives the causes that stop the model calls: a spent budget, a chat model that is not callable, and the last model call that the provider refused. The causes come from the records of the app, not from the agent. TASK-210.33 can add its cause to the same list. The agent posts no chat message for a waiting item.
4. UI: one banner with the causes and the number of waiting items, in the chat and on the machine screen.
5. Tests: request forms, store, reasoning over tool calls and turns, history of each API form, worker, meter records of a Responses call through the real relay, route, banner.
6. Spec sections 3.5, 5.1, 13, 18.1 and 18.7, docs/api.md, changes/TASK-210.36.md. IMAGE_VERSION stays 4. providers/relay.py stays as it is (TASK-210.35): report each gap in it.

7. Fix round after the review: B1, S1 to S4, the nits, reasoning_effort, then the gap of AC 4 in providers/relay.py after the merge of main.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch machine-responses-api. The agent calls openai/ models with the Responses API, with the plain model ID, because Pydantic AI finds no profile for a prefixed ID. Items wait after a refused call. The app route machine/problems and one box in the UI show the cause (design-machine 18.8).

AC 4 is open. The records are correct for a completed call. The relay reads no usage from response.incomplete, so a stream that hits its output limit has an estimated cost. A strict xfail test in test_machine_responses.py covers it. The fix is in providers/relay.py (_Seen.read), which TASK-210.35 changes.

No test used a real provider. One real turn with an OpenAI model on the VM is still necessary.

2026-12-10 lead: the review found one blocker (an item with paid calls before a refusal repeats without a limit) and 4 findings to fix. A fix round runs. It also adds the reasoning effort and the cost of a cut stream.
<!-- SECTION:NOTES:END -->
