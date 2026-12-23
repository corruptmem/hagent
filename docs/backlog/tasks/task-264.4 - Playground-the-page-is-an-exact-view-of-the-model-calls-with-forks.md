---
id: TASK-264.4
title: 'Playground: the page is an exact view of the model calls, with forks'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-23 22:19'
updated_date: '2026-12-23 22:27'
labels: []
dependencies: []
parent_task_id: TASK-264
ordinal: 406000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The page shows only what the model got and gave, so the page and the recorded calls hold the same content. A call that continues the known history appends to the chat. A call that changes it, for example after a compaction, starts a fork with a link to the chat before the change.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The page shows the instructions, the tools, each input item and each output item of the model calls
- [x] #2 A test rebuilds each request and each response from the data of the page
- [x] #3 A real compaction starts a fork with a link to the earlier one, and the earlier one stays readable
- [x] #4 A normal chat with tools and reasoning stays one fork on an OpenAI and an OpenRouter model
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. playground/conversation.py: recorded calls in, forks out. 2. The page draws only the forks. 3. Tests with made-up data for the three APIs, then real chats.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The page of the playground comes only from the recorded model calls (template commit f6d04fb). A request that changes the history starts a fork with a link. Tests rebuild each request and answer from the rows, for the three APIs. Real chats with tools and reasoning on OpenAI and OpenRouter stayed one fork. A small history limit gave real compactions and a chain of three forks. A headless browser used the links, a question, Stop and the phone width. Anthropic has only made-up data: no key is here. Finding: with OpenRouter the agent does not send reasoning_details back.
<!-- SECTION:FINAL_SUMMARY:END -->
