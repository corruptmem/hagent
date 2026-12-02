---
id: TASK-103
title: Detailed reasoning summaries and a plain Thinking label
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 00:41'
updated_date: '2026-12-02 00:55'
labels: []
dependencies: []
priority: medium
type: feature
ordinal: 146000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live OpenAI turns show 'Thinking (hidden by the provider)' for most thinking parts: the app asks with thinking_summary=True, which Pydantic AI sends as reasoning.summary='auto', and OpenAI often returns no summary text (turn 275 of a live agent: 4 of 5 thinking parts empty). No summary refusal is logged. Pydantic AI's unified thinking_summary only sends 'auto'; openai_reasoning_summary sends its value unconditionally, also to a request that does not reason.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 OpenAI Responses requests that reason ask for reasoning.summary='detailed' (only when the request reasons, as Pydantic AI's thinking_summary does); a model that refuses 'detailed' falls back to 'auto' before it falls back to no summary (SummaryFallbackModel)
- [x] #2 A thinking part without text shows the plain label 'Thinking', in the same font and size as the summary line of an expandable thinking part, but not expandable (no disclosure marker, no click)
- [x] #3 Tests: request body for reasoning and non-reasoning requests; the detailed-to-auto fallback; the frontend label
- [x] #4 Docs (providers/reasoning.py docstring, design or api where they mention the label) and a changes/ fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. providers/reasoning.py: SummaryFallbackModel adds openai_reasoning_summary='detailed' only for an OpenAI Responses request that reasons (Pydantic AI reasoning_active with the resolved thinking setting). A refusal of 'detailed' falls back to thinking_summary alone ('auto'); a refusal of 'auto' falls back to no summary. SummaryRefusals remembers the level per provider and model.
2. Tests in test_providers_reasoning.py: detailed in the body of a reasoning request, nothing for a non-reasoning request, gpt-4.1 and OpenRouter, the detailed->auto->none chain.
3. Transcript.tsx: a thinking part without text shows a plain 'Thinking' label in the summary-line style, no disclosure. Expanded thinking text renders as Markdown with the chat reply renderer and sanitising, muted style (operator addition).
4. Frontend tests, docstring and docs, changes/TASK-103.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator addition (lead message): render the expanded thinking text as Markdown with the same renderer and sanitising as the chat reply (no raw HTML), in a muted style; add a frontend test. Extra acceptance item: AC5 thinking text renders as Markdown.

Implemented. SummaryFallbackModel adds openai_reasoning_summary='detailed' only for an OpenAIResponsesModel request that reasons; it decides with Pydantic AI reasoning_active (pydantic_ai.models.openai._reasoning, a private module) after it moves the thinking setting to the request parameters as prepare_request does. Refusal chain: detailed -> auto (thinking_summary only) -> no summary; SummaryRefusals keeps the refused level per provider and model (refused(), refused_detailed()). Frontend: a thinking part without text (hidden or empty) shows a plain 'Thinking' label (step-category span in .transcript-step-plain, no details/summary); an opened summary renders with the chat Markdown component, class transcript-thinking (muted, small). Docs: reasoning.py docstring, design.md section 16; api.md needs no change. Tests: test_providers_reasoning.py (detailed for reasoning requests, none without reasoning, gpt-4.1, OpenRouter, detailed->auto fallback, detailed->auto->none chain, streamed and unstreamed), Transcript.test.tsx (plain label, Markdown with raw HTML as text). Ran: touched pytest files (52 passed), npm run check (479 passed). Full mise run check not run (lead runs it after merge).

Follow-up: added a test that a run with the Pydantic AI Thinking capability (the code-turn path, no reference effort) sends reasoning.summary=detailed. Updated the SummaryFallbackModel mentions in providers/chat.py and providers/service.py. Risk: _request_reasons imports pydantic_ai.models.openai._reasoning.reasoning_active, a private module; a Pydantic AI upgrade can move it (the request-body tests catch a change).

Lead review fix: removed the private import pydantic_ai.models.openai._reasoning. _request_reasons now decides from public data only: openai_reasoning_effort in the merged settings (the app sets none), then ModelRequestParameters.thinking or the thinking setting (when the profile accepts it), then the profile flags thinking_always_enabled and thinking_enabled_by_default. Ran test_pydantic_ai_private.py, test_providers_reasoning.py, test_providers_chat.py, test_changelog.py: 64 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
OpenAI requests that reason ask for reasoning.summary=detailed (decided from public data only), with a detailed -> auto -> none fallback per model. An empty thinking part shows a plain 'Thinking' label in the summary font, not expandable; expanded thinking renders as sanitised Markdown. Lead review caught a private Pydantic AI import (guard test); fixed. Full check 4114 passed. Released in 0.5.16.
<!-- SECTION:FINAL_SUMMARY:END -->
