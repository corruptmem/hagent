---
id: TASK-77
title: >-
  Replace RetryingModel's private Pydantic AI hooks with RetryOnModelErrors
  where possible
status: To Do
assignee: []
created_date: '2026-11-30 16:08'
labels:
  - providers
dependencies: []
priority: low
type: chore
ordinal: 116000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-76 made router/retry.py import pydantic_ai._fallback.request_stream_until_first_event and pydantic_ai.models._request_timeout (private). Pydantic AI 2.77 has the public capability RetryOnModelErrors (one request_timeout deadline over all attempts, stream retry only before output). Move agent runs to it where it fits; keep RetryingModel only for non-Agent callers (rules models, self.ask_model) and document why.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Agent runs use RetryOnModelErrors or the notes explain why not
- [ ] #2 No private pydantic_ai import remains, or each is listed with a test that fails loudly on a change
<!-- AC:END -->
