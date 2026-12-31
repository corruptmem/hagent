---
id: TASK-305
title: Remove the unused chat-model path of the app
status: Done
assignee: []
created_date: '2026-12-31 22:14'
updated_date: '2026-12-31 23:18'
labels:
  - app
dependencies: []
priority: medium
ordinal: 565000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The router keeps a factory for chat models but never calls it. The agents call the models through the relay since the change to machine agents only. Much of providers/chat.py, anthropic_model.py, breakpoints.py and retry.py is dead, but the relay, the prices, the catalogue and the skills still use some helpers. Cut the dead part and make the Pydantic AI dependency and the start of the app smaller.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The factory, the router part that keeps it, and all code that only they reach are gone, with their tests
- [x] #2 The relay, the spend, the prices, the model list, the effort limits and the decision models behave as before. The tests of these parts pass with no change of what they expect
- [x] #3 No dead helper stays in providers: a search of each public name shows a user
- [x] #4 The dependency on Pydantic AI has only the parts that the app uses, or is gone. The image size before and after is stated
- [x] #5 The import time and the memory of the app at the start are measured before and after
- [x] #6 The documents name no removed part
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The unused chat-model path is gone: factory, router part, chat.py, anthropic_model.py, breakpoints.py, reasoning.py, most of retry.py, and two settings that had no effect. App code -2,528/+133 lines, tests -2,559/+128 in the first part. pydantic-ai-slim stays without extras for the profiles and the skill scanner; the SDKs of Anthropic and OpenAI are gone. Medians before and after: import 7.2 and 2.2 s, memory after the import 204 and 130 MB, packages 192 and 115 MB, image 548 and 494 MB. A review by another company's model found nothing. The new image started in an empty folder and was healthy. Landed as 7667f621 and 88e06edd. Not live. Not checked: a start with the data of the real installation.
<!-- SECTION:FINAL_SUMMARY:END -->
