---
id: TASK-81
title: Show reasoning summaries instead of hidden thinking
status: Done
assignee:
  - '@builder'
created_date: '2026-12-01 00:09'
updated_date: '2026-12-01 09:44'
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
- [x] #1 Requests that think send thinking_summary=True; a test checks the request body of the OpenAI Responses model (reasoning.summary=auto)
- [x] #2 A provider error that refuses reasoning summaries makes the request retry once without them, and later requests to the same provider and model skip the summary; a test with a fake transport covers it
- [x] #3 The chat transcript shows the summary text as a Thinking step when the provider returns one, and still shows the hidden label when it does not
- [x] #4 Metering is unchanged: a test shows the same usage record with and without a summary
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. providers/reasoning.py: SummaryFallbackModel (WrapperModel) adds thinking_summary=True to each request unless the (provider, model) pair is in the refused set of ProvidersComponent; on a 400 that names reasoning summaries, retry once without the summary, and remember the pair when the retry gets past the error. request and request_stream (retry only before the stream opens).
2. ProvidersComponent.chat_model wraps the provider model inside MeteredModel, so every chat model (pipeline, code, side models) gets it and the meter records one call.
3. Tests: request body (reasoning.summary=auto), OpenRouter body unchanged, fallback with fake transport, refusal remembered per provider and model, metering same with and without summary, transcript thinking step with summary and hidden label (backend and frontend).
4. Docs: reasoning.py docstring, design section 16 if it lists sent fields, CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented in commit 4b85f0d.
- providers/reasoning.py: SummaryFallbackModel (WrapperModel) adds thinking_summary=True to each request. On an HTTP 400 that names reasoning summaries (refused_summary), it sends the request again once without the setting. When the retry gets past the error, it adds the provider and model to SummaryRefusals. A streamed request is retried only when the stream fails to open.
- providers/service.py: chat_model puts SummaryFallbackModel between MeteredModel and the provider model, so pipeline turns, code turns and side models all get it. The meter records one call, and a refused request costs nothing. ProvidersComponent.summary_refusals holds the refusals until the app restarts.
- The setting is removed on fallback, not set to False, because Pydantic AI sends False to OpenRouter as reasoning.exclude.
- Pydantic AI writes reasoning.summary=auto only when the request reasons. GPT-5.1 and later do not reason by default, so with no effort they get no summary. Code turns with the thinking capability always send an effort.
- Transcript: no code change. ThinkingPart content holds the summary, and code/transcript.py and Transcript.tsx already show text or the hidden label.
- Tests: test_providers_reasoning.py (request body, OpenRouter body, streamed and unstreamed fallback, refusal remembered per provider and model, other 400 not retried, failed retry not remembered, transcript with and without a summary, same usage record). Transcript.test.tsx covers summary and hidden label.
- Docs: design.md section 16, reasoning.py and chat.py docstrings, CHANGELOG Unreleased.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2. OpenAI reasoning requests ask for a summary; the chat shows it as a Thinking step. A 400 that refuses reasoning.summary (param match) retries once without it and the model is remembered until restart, with a log line.
<!-- SECTION:FINAL_SUMMARY:END -->
