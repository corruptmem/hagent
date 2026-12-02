---
id: TASK-99
title: Compact a code agent conversation before its prompt cache expires
status: Done
assignee:
  - '@builder'
created_date: '2026-12-01 23:41'
updated_date: '2026-12-02 00:33'
labels: []
dependencies: []
priority: medium
type: feature
ordinal: 142000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator idea: watch when the provider prompt cache of a code agent's conversation is about to expire. When no turn is due before it expires, compact the conversation while the cache is still warm (the compaction request reads the history at the cached price), so the next turn starts from a smaller history and pays a cache write or uncached input for less. Compare with the alternatives that exist today: a longer cache lifetime (models.cache_lifetime / default_cache_lifetime; Anthropic 1 h, OpenAI extended retention) and doing nothing. Live data (2026-12-01): Climate Fusion wakes hourly, conversation turns of 0.9-4.7 M input tokens, 0.87-4.3 M cached, cache writes 66-290 k, cost 0.14-1.02 USD; Occupancy wakes every 15 min, 1.1-1.7 M input, 72-102 k cache writes, about 0.2 USD; no cache lifetime setting is set (provider defaults).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A cost model per provider form (cache write price, cached read price, uncached price, lifetime) decides per conversation whether a pre-expiry compaction saves money against the next turn, against a longer cache lifetime, and against doing nothing; the notes give the numbers for the two live wake patterns above
- [x] #2 When it saves money, the app compacts the conversation once shortly before the cache expires and no turn is due before that time; it never runs during a turn, it is metered and budget-checked, and it uses the existing compaction path
- [x] #3 An agent setting turns it off; the operator can see each pre-expiry compaction (event and chat note)
- [x] #4 Tests with a fake clock and fake model cover: due turn before expiry (no compaction), idle past expiry (one compaction), budget spent (none), and the cost-model decision
- [x] #5 Docs (design-code-first, api, help) and a changes/ fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Cost model (code/precompaction.py, pure): per conversation, from the context of the newest response, the price table rates of the chat model and the cache entry of its form, compute (a) nothing, (b) pre-expiry compaction, (c) the longest lifetime of the form. Decide (b) only when the compaction reads the conversation cache (native compaction) and (b) < (a).
2. Timing: the cache window of the chat model (refusal.cache_window) from the request of the newest answer (refusal.last_answer_at). Due a lead time before expiry.
3. Waker.check_precompaction (60 s timer with the schedule check): skip a running turn, a pending wake, a [wake] fire or the 24 h default wake before the expiry, a spent budget, the setting off, and a history whose newest run is already a pre-expiry compaction. Holds the turn slot of the agent while it runs; a wake that arrives meanwhile starts after it.
4. ConversationRunner.precompact: the same agent as a turn (_agent), Pydantic AI Agent.compact_history(reason='cache_expiry'), so the request has the instructions, tools and settings of the turn. StepPersistence stores it as run code-<agent>-<turn>-cache (metadata turn + cursor of the source run + a flag). Metered (purpose code_compaction), budget-checked by the meter. Brain commit after.
5. Event cache_compaction in code_repo_events with the numbers; the transcript shows it as a note of the turn, and skips the compaction run as a turn run.
6. Setting capabilities.cache_expiry_compaction (default true), frontend form + help.
7. Tests (fake clock, fake compacting model): due turn before expiry, idle past expiry (one compaction, same instructions/tools), budget spent, setting off, cost model decisions.
8. Docs: design-code-first, api, help; changes/TASK-99.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Phase 1 cost model (2026-12-01).

Sources: genai-prices in the app (openai gpt-5.6-luna: input 0.20, cached 0.02, output 1.20 USD/M; terra 2.00/0.20/12.00; Anthropic opus-5.5 4.00/0.20/20.00, sonnet-5.5 2.00/0.10/10.00), the lifetime table (providers/cache.py: openai_ttl default 30m, write 1.25x, 12h 2.5x; anthropic_cache_control default 5m, write 1.25x, 1h 2x), COMPACTION_TARGET_TOKENS 60,000.

Model of the live agents: the cheapest live turn costs 0.14 USD with 0.87 M cached tokens. Cached reads alone cost 0.174 USD on terra or opus and, with the cache writes, more than 0.14 USD on sonnet. Only gpt-5.6-luna on the openai_ttl form fits. Provider default lifetime: 30 minutes.

Facts that decide the design:
- The summary path (TieredCompaction, SummarizingCompaction) sends a new transcript prompt to the summary model. It never reads the conversation cache, so its timing gives no cache saving. The decision returns no for it.
- Native compaction (OpenAI Responses) sends the conversation's own request, so it reads the cache. Between turns, it keeps only the last response (pydantic_ai _turn_start), so the history after it is about the compaction item plus the last reply.
- Pydantic AI has Agent.compact_history(reason='cache_expiry'): a run that compacts and ends, with the turn's instructions, tools and settings.

Next-turn input cost, simulated per request with in-turn compaction at 60k (instructions+tools 15k, compaction item 3k, live writes per turn 66-290k):
- Climate Fusion, hourly wake, cache expired (30m < 60m). luna: history 10k: a 0.031 / b 0.034 / c 0.030 (b loses 0.002). History 25k: a 0.046 / b 0.034 / c 0.046. History 40k: a 0.047 / b 0.034 / c 0.044. Long turn (100 requests), 40k: a 0.166 / b 0.153 / c 0.193. Saving 0.001-0.013 USD per wake, up to about 0.3 USD/day, against a live cost of about 3-24 USD/day. On terra the numbers are 10x.
- Occupancy, 15 min wake: the 30m cache stays warm, so a wake is due before expiry and (b) never runs. With the Anthropic 5m default each gap expires; the summary path then gives no cache saving.
- (c) loses on openai_ttl: 12h doubles each cache write of the turn (2.5x vs 1.25x), more than the warm first read saves. Anthropic 1h on an hourly wake is not a real option: the lifetime equals the gap.

Decision: (b) beats (a) and (c) on the native path when the history is about 25k tokens or more. Build it, with the decision per conversation, and only for the native path.

Built (2026-12-02).
- code/precompaction.py: cost model (costs, decide), timing (due_window, in_window), Plan. Prices come from PriceTable.cost of the meter, so overrides and OpenRouter prices apply. The longest lifetime of the form is priced for the event only; the app does not switch lifetimes.
- ConversationRunner.cache_plan and compact_before_expiry: the agent of a turn (_agent with cache_compaction=True), Pydantic AI Agent.compact_history(reason='cache_expiry'). StepPersistence stores run code-<agent>-<turn>-cache with META_TURN, META_CURSOR of the source run and hagent_cache_compaction. Event cache_compaction with the cost-model numbers and the call cost.
- Waker.check_cache_expiry on the 60 s schedule timer: idle agent only (no running turn, empty pending wake, budget left), no [wake] fire or default wake before the expiry. Holds the turn slot; a reason that arrives meanwhile starts its turn after.
- Transcript: the cache run is not read as a turn; the event is a note of the turn (cache_text).
- Setting capabilities.cache_expiry_compaction (default true), frontend form and help, docs/api.md, design-code-first 11.3 and 19.1, changes/TASK-99.md.
- Harness issue found: the stream watch of DetectLoops wraps pydantic_ai _Compacted (the end of a compaction-only run) in a BaseExceptionGroup, so compact_history fails with DetectLoops present. The compaction agent leaves both DetectLoops out (_loop_checks); they change no request, so the cache prefix stays the same. A test with each capability on checks that the compaction request has the turn's instructions and tool list (deferred tools included). Worth an upstream issue.
- Estimates in the model: compacted context 20,000 tokens, compaction item 3,000 output tokens, lead 3 min, latest start 30 s before expiry. OpenAI's real billing of /responses/compact and the real item size are not confirmed; check the first live cache_compaction events (compacted_tokens, cost_usd) against them.
- Tests: app/tests/test_code_cache_compaction.py (14). Touched suites passed: 354 tests. ruff, mypy (445 files) and npm run check passed. Full mise run check not run (lead runs it after merge).

Review follow-up (2026-12-02).
- compact_before_expiry now checks that the newest complete snapshot is the -cache run; else the event says failed ('the compacted history has no complete snapshot'). Test added. CurrentTime appends an hour change as a request (on_change='append'): the instructions prefix stays, and a trailing request is still provider-valid, so the snapshot stays complete.
- Run ID code-<agent>-<turn>-cache: no parser runs int() on the last segment of an invocation ID. transcript._RUN_ID accepts it. The provider-calls list LEFT JOINs invocations, so the compaction call shows with no invocation row. The brain commit holds the run (test asserts brain_runs).
- Frontend: cache_compaction_ended also refreshes the inspect lists; each code_wakes event already refetches the transcript head.
- Decision reading of AC #1: the app compacts when (b) < (a). (c) is priced and recorded in the event, not a gate, because the app does not switch the lifetime.
- Side effect: each compacted turn uses two of the 50 tree runs (MAX_TREE_RUNS), so ConversationSearch covers about half as many turns in the tree; git keeps the rest.
- The feature runs only on a model with provider compaction (openai direct, Responses) and native_compaction on. Through OpenRouter it never runs.

Review fixes (2026-12-02, reviewer t3: approve with S1, S2).
- S1: Waker._compact spawns _after only when the compaction was not cancelled, so Waker.close or a stop of the agent starts no turn. Test: gated compaction, pending chat, close(), no turn (fails without the fix).
- S2: the plan cache key holds the conversation start, and _compact returns 'skipped' (no event, no run, no commit) when history.new or the history is empty. Test: cached plan, new conversation, cache_plan None, compaction skipped (fails without the fix).
- N1: _State.compacting; the chat hold text, the stop log and the 409 text of a new conversation say that a cache compaction runs. stop_turn does not publish turn_ended for a compaction.
- Upstream draft (not filed): docs/upstream/detectloops-compact-history.md with docs/upstream/detectloops_compact_history_repro.py. It reproduces only on a streamed run (an event stream handler); a run that does not stream compacts.
- Touched tests: test_code_cache_compaction (17), test_code_wakes, test_code_chat, test_code_transcript: 134 passed. ruff and mypy (445 files) passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Shortly before a code agent's prompt cache expires, with the agent idle and no wake due before the expiry, the app runs the provider compaction (Agent.compact_history on the turn's agent build) so the request reads the warm cache and the next turn starts smaller. A cost model per provider form decides; only OpenAI native compaction benefits (summary compaction never reads the cache). Live: Climate Fusion (hourly, terra) qualifies; 15-minute agents never trigger. Metered (code_compaction), budget-checked, event + chat note, capabilities.cache_expiry_compaction to turn it off. DetectLoops left out of the compaction build (upstream bug draft in docs/upstream). Review: approve; S1/S2 fixed. Full check 4112 passed. Released in 0.5.15.
<!-- SECTION:FINAL_SUMMARY:END -->
