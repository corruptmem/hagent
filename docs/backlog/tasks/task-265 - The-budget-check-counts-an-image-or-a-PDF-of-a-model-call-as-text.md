---
id: TASK-265
title: The budget check counts an image or a PDF of a model call as text
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-23 23:33'
updated_date: '2026-12-29 03:55'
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
- [ ] #2 A test covers the image and PDF forms of the OpenAI and Anthropic APIs
<!-- AC:END -->
