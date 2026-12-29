---
id: TASK-265
title: The budget check counts an image or a PDF of a model call as text
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-23 23:33'
updated_date: '2026-12-29 05:15'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 410000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The relay reserves the budget of a call by the size of its JSON: 4 characters are one token (Relay._estimate in providers/relay.py). An image or a PDF is base64 text in this JSON, so 1 MB counts as about 340,000 tokens. A provider counts far fewer. So an agent with a small budget gets a refusal (HTTP 402) for a call that costs little. The default agent works around it: it keeps a file only until its turn ends.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The reservation of a call with an image or a PDF does not count its base64 data as text
- [x] #2 A test covers the image and PDF forms of the OpenAI and Anthropic APIs
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-29: landed in e8dabb6b, not deployed. The full check passed on the merge e8dabb6b: 5921 app tests, 458 and 316 integration tests, web and hagent-cli. Not deployed. Images reserve by their size in pixels and the rules of each provider. Criterion 1 is met for images only. A PDF still reserves by its encoded size. Two review rounds broke each cheap page estimate: a forged or plain text PDF cost 32 to 455 times its reservation. The operator must decide if the task closes for images only.
<!-- SECTION:NOTES:END -->
