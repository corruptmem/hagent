---
id: TASK-91
title: Record the provider request ID with each provider error
status: To Do
assignee: []
created_date: '2026-12-01 09:48'
labels:
  - providers
dependencies: []
priority: medium
ordinal: 134000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
OpenAI (and OpenRouter) return a request ID header (x-request-id) with each response. Support needs it to look up a request. Today hagent stores only the error text of a failed provider request, so a refused turn (for example 'blocked by our safety systems') has nothing to send to support. Store the request ID with each provider error and show it where the operator sees the error.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A failed provider request records the provider request ID (when the response has one) with the error: in the turn error, the invocation detail and provider_calls
- [ ] #2 The code agent chat and the invocation view show the ID next to the error, so the operator can copy it
- [ ] #3 Tests with a fake transport cover a 400 refusal, a 5xx and a streamed failure; a response without the header records no ID
- [ ] #4 docs/api.md and the CHANGELOG describe the new field
<!-- AC:END -->
