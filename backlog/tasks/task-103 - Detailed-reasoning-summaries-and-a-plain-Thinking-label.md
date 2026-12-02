---
id: TASK-103
title: Detailed reasoning summaries and a plain Thinking label
status: To Do
assignee: []
created_date: '2026-12-02 00:41'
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
- [ ] #1 OpenAI Responses requests that reason ask for reasoning.summary='detailed' (only when the request reasons, as Pydantic AI's thinking_summary does); a model that refuses 'detailed' falls back to 'auto' before it falls back to no summary (SummaryFallbackModel)
- [ ] #2 A thinking part without text shows the plain label 'Thinking', in the same font and size as the summary line of an expandable thinking part, but not expandable (no disclosure marker, no click)
- [ ] #3 Tests: request body for reasoning and non-reasoning requests; the detailed-to-auto fallback; the frontend label
- [ ] #4 Docs (providers/reasoning.py docstring, design or api where they mention the label) and a changes/ fragment
<!-- AC:END -->
