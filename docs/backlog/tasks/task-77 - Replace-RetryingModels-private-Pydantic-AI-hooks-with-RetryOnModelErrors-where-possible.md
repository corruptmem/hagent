---
id: TASK-77
title: >-
  Replace RetryingModel's private Pydantic AI hooks with RetryOnModelErrors
  where possible
status: Done
assignee:
  - '@claude'
created_date: '2026-11-30 16:08'
updated_date: '2026-12-01 06:37'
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
- [x] #1 Agent runs use RetryOnModelErrors or the notes explain why not
- [x] #2 No private pydantic_ai import remains, or each is listed with a test that fails loudly on a change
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Commit 512d1c4. mise run check passes (app 3830 passed, integration 57 + 10, frontend 462).

AC #1: the agent runs that the app builds retry with RetryOnModelErrors (providers/retry.py model_retries, a subclass that logs each retry). The sites: turn runner, code turn, helper sub-agent, epoch summaries, tool result summaries, self.ask_model and handler decisions (pipeline/models.py). The retry_on predicate is hagent's retryable (ProviderHTTPError, HTTP 429/5xx), with ModelRequestTimeout excluded. RetryingChatModels still gives a RetryingModel; agent_model() takes it off and gives the capability, so no request retries twice.
- The task description said to keep RetryingModel for rules models and self.ask_model. That did not hold: self.ask_model and the handler decisions run an Agent, and the rules stage has its own loop (it uses only RetryPolicy and retryable).
- Why RetryingModel stays: Advisor, SmartSearch, TrajectoryJudge, FileUnderstanding and SummarizingCompaction get the side model and build Agents of their own. The app cannot add a capability to those agents. side_model() keeps RetryingModel outermost, so the helper agent takes it off.
- RetryingModel now uses only public API. The graph's request_timeout deadline covers all its attempts (no _start_request_deadline override). Its request_stream retries only a stream that fails to open, not an error in the first event (no public way to read ahead). The agents that get it call request(), and MeteredModel.request reads the whole stream, so a failed stream is still retried there.

AC #2: router/retry.py is gone, with its imports of pydantic_ai._fallback and models._request_timeout. chat.py compact_messages enforces request_timeout with asyncio.timeout and the public ModelRequestTimeout. The private import that remains: models._prompt_cache.LOOKBACK_SAFE_BLOCKS (providers/breakpoints.py). tests/test_pydantic_ai_private.py pins its value (18) and the private OpenRouterModel and OpenAIResponsesModel methods that breakpoints.py and chat.py use. It fails when any other private pydantic_ai import appears in app/src.

Behaviour changes (CHANGELOG): each wait has jitter (up to half off). The runtime honours retry_after and does not retry when that wait is longer than retry_max_delay. The per-attempt cost records stay the same.

Environment: a first full check hung, probably because /dev/shm filled (1.9 GB of pytest temp folders); I stopped it and deleted the folders. The integration venv of this worktree had a broken homeassistant install; uv sync --reinstall-package homeassistant fixed it.

Review fixes (review77 should-fix 1-3):
- The private-import guard (tests/test_pydantic_ai_private.py) also finds a private name after import, for example from pydantic_ai.models import _request_timeout, also in a bracketed list. The module docstring states what the test checks and what it does not check (pydantic_ai_harness, getattr).
- docs/design.md section 18 and the CHANGELOG: jitter and retry_after apply to an agent run. RetryingModel adds no jitter and does not read retry_after.
- tests/test_retry_layers.py: one test per agent_model site (self.ask_model, handler decision, epoch summary, tool result summary, helper agent). A model fails 5 times, the policy has 3 attempts, and the provider gets exactly 3 requests. test_code_conversation.py has the same check for the code turn. With a temporary change that keeps RetryingModel in agent_model, all 6 tests fail (9 calls or an ok turn).
- mise run check passes (app 3836 passed, 11 skipped; integration 57 + 10; frontend 462).
- Not done: review note 11 (three private pydantic_ai_harness imports with no canary). It was there before TASK-77 and is outside AC #2.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2. Agent runs retry with RetryOnModelErrors; RetryingModel stays for capability-owned models. One-retry-layer tests for each site; wider private-import guard. Follow-up: three private pydantic_ai_harness imports have no guard test.
<!-- SECTION:FINAL_SUMMARY:END -->
