---
id: TASK-81
title: Show reasoning summaries instead of hidden thinking
status: To Do
assignee: []
created_date: '2026-12-01 00:09'
labels:
  - providers
dependencies: []
priority: medium
ordinal: 120000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The chat transcript shows 'Thinking (hidden by the provider)' for OpenAI reasoning models. Pydantic AI asks OpenAI (Responses API) for reasoning summaries only when the model setting thinking_summary is True (sent as reasoning.summary='auto'); hagent never sets it (providers/reasoning.py reasoning_settings, code/capabilities.py Thinking). OpenAI can require organization verification for summaries, so a request with a summary can fail on an unverified organization. Fix: send thinking_summary=True wherever hagent asks for thinking (pipeline turns, code turns, side models where it applies), and fall back without it when the provider refuses the summary, remembering the refusal per provider and model so later requests do not fail first. Store the summary text in the turn history so the transcript shows it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Requests that think send thinking_summary=True; a test checks the request body of the OpenAI Responses model (reasoning.summary=auto)
- [ ] #2 A provider error that refuses reasoning summaries makes the request retry once without them, and later requests to the same provider and model skip the summary; a test with a fake transport covers it
- [ ] #3 The chat transcript shows the summary text as a Thinking step when the provider returns one, and still shows the hidden label when it does not
- [ ] #4 Metering is unchanged: a test shows the same usage record with and without a summary
<!-- AC:END -->
