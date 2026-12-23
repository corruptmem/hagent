---
id: TASK-63
title: Use native structured output so structured turns carry reasoning
status: To Do
assignee: []
created_date: '2026-11-26 01:04'
labels:
  - turns
dependencies:
  - TASK-60
ordinal: 74000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Follow-up to TASK-60. Structured results use StructuredDict, which Pydantic AI implements as an output tool (a final call to a hidden 'result' tool). The Responses API needs every tool call followed by its output and keeps a reasoning item with the item that follows it, so such a final response cannot be replayed and the turn stores no reasoning. Pydantic AI NativeOutput has the provider enforce the JSON schema on a text answer instead, so the final response is reasoning plus text and replays as is. Built-in first (TASK-62 policy).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Structured result turns (definition result.type structured, and AI Task result_schema) use Pydantic AI NativeOutput where the model profile supports native JSON-schema output, and keep the output tool otherwise
- [ ] #2 Their final response stores and replays reasoning like a text turn (TASK-60 rules: same provider and model, bounds, epoch and cache stability)
- [ ] #3 Schema validation, retries and error messages behave as before; tests cover a valid result, an invalid result with retry, and a model without native support
- [ ] #4 Fork handlers on agents with a structured result type: re-check the TASK-58 rule that they always decline, and document the outcome
- [ ] #5 Docs (design, api, the TASK-60 ADR follow-up) updated
<!-- AC:END -->
