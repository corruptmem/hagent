---
id: TASK-77
title: >-
  Replace RetryingModel's private Pydantic AI hooks with RetryOnModelErrors
  where possible
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-30 16:08'
updated_date: '2026-11-30 22:06'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Move RetryPolicy, retryable and RetryingModel to providers/retry.py (turns and code import it; router imports turns, so router/retry.py would make an import cycle).
2. Add model_retries(policy): a RetryOnModelErrors with hagent's retryable predicate (ModelRequestTimeout excluded) and a warning log per retry.
3. Agent runs that hagent builds (turn runner, code turn, helper sub-agent, summaries, tool result summaries, self.ask_model, handler decisions) take the plain model and the capability (agent_model helper).
4. RetryingModel stays only for side models that Pydantic AI / harness capabilities give to agents of their own (Advisor, SmartSearch, TrajectoryJudge, FileUnderstanding, SummarizingCompaction). It uses only public API: request retries; a stream retries only when it fails to open; the agent graph's request_timeout deadline covers all attempts, so no private deadline hooks.
5. compact_messages: enforce request_timeout with asyncio.timeout and the public ModelRequestTimeout instead of models._request_timeout.
6. Canary test for the private Pydantic AI names that stay (breakpoints.py: models._prompt_cache.LOOKBACK_SAFE_BLOCKS and OpenRouterModel private methods).
7. Port the retry tests to agent runs; docs (design section 18, chat.py docstring), CHANGELOG.
<!-- SECTION:PLAN:END -->
