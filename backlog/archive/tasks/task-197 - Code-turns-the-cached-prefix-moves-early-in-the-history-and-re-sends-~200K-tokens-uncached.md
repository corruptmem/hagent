---
id: TASK-197
title: >-
  Code turns: the cached prefix moves early in the history and re-sends ~200K
  tokens uncached
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 10:18'
updated_date: '2026-12-18 22:25'
labels:
  - bug
  - observing
dependencies: []
priority: high
ordinal: 240000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live evidence 2026-12-07 01:35-10:15 UTC (hagent log, WarnOnCacheBusts): 98 CacheBustWarning lines, about 8.7M tokens re-sent uncached (about $65 at Opus 1 h write prices). 58 busts were above 50K tokens. They happen mid-turn, 3-25 s after the previous request, inside the 1 h retention window. The cached read collapses to a fixed early point per agent (29,909 / 30,242 / 32,821 / 34,711 / 17,410 tokens) while the request size stays the same, so a part early in the history changes in place, not at the tail. The same happens between turns: Climate Fusion turn 804 (chat, 10:12) read 34,711 of 219,402 tokens and wrote 184,689 ($1.47) 29 min after turn 800's last request; turns 796 and 799 started the same way (read 17,410, write 195K/226K). TASK-194 cannot catch this: the cache is warm by time. Possible causes to check: the reset notice or the focus/CurrentStatePart after a reset, Planning or pinned state re-injected early, kept prompts moved after the notice, prune_tool_result on an early result, ToolResultCollapse with keep_full above 1, ClampOversizedMessages, the snapshot saved at turn end differing from the last request (failed or budget-stopped turns, _newest_complete), OpenRouter cache breakpoint placement (breakpoints.py).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Root cause(s) found with a reproduction: a realistic code turn with the full capability stack and a recording fake model; a diff of consecutive requests shows which part changes before the tail
- [x] #2 Fix: consecutive requests within a turn are prefix-stable except at deliberate resets and documented events
- [x] #3 Fix: the first request of a turn after a complete turn, inside the cache window, extends the cached prefix of the previous turn's last request
- [x] #4 A regression test asserts prefix stability across requests and across two turns
- [ ] #5 Live: CacheBustWarning count drops; report the count over 6 h after deploy
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Build a reproduction: ConversationRunner rig with the production OpenRouter chat model (ProvidersEnv, fake provider with a callable reply hook), default capabilities, 1 h cache lifetime, medium effort. Record each wire body.
2. Run cases: many tool calls, run_code with nested calls, inbox chat mid-turn, prune_tool_result, compact_context, automatic reset, second turn after a complete turn, turn after a failed or budget-stopped turn, reminders, loop warning, judge/verifier feedback, hour change, spill across turns.
3. Diff consecutive requests (tools, system, messages without cache marks) and breakpoint reach. Report the first differing part per case.
4. Fix each cause at the source; keep deliberate features and report their cost.
5. Regression test: prefix stability across requests and across two turns.
6. Changelog fragment, design doc update, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Reproduction: tests/helpers/wire.py runs ConversationRunner with the production OpenRouter chat model (ProvidersComponent.chat_model, Opus 5.5, 1h, medium effort), the file tools, spill store and refusal fallback on a fake provider API, and diffs the request bodies (breakpoint prefix and append-only).
Found on the wire: (1) after each reset the notice was the first system message, before the instructions (StepsResetCompaction dropped the first request's prompt; Pydantic AI inserts instructions after leading system messages): each reset rewrote the instructions cache and changed the OpenRouter sticky key. Live match: the 6 busts that read 17,323/17,410 tokens at ~260K estimated tokens. Fix: prompts of the run before the notice. (2) The commit reminder was request-scoped: on the OpenRouter route it goes with one request only, so the next request lost an earlier message (breaks the Opus 5.5 preserved-thinking prefix check, not the breakpoint prefix). Fix: Reminder(scope='conversation'). (3) ReportStaleFiles has the same request-scoped notice and no option (harness limit, reported).
Stable on the wire (no in-place change): many tool calls, parallel calls, run_code with nested calls, plan tools, file write/edit/read, run_command, memory writes, AGENTS.md edit, inbox chat mid-turn, hour change mid-turn and between turns (Pydantic AI appends the new value), DetectLoops warning, failed turn (next turn continues from the last complete snapshot), next turn after reset/compact_context.
Deliberate: prune_tool_result (from the pruned result), search_tools (tool definitions change: whole request), goal change between turns (system message 1: whole request after the tools), resets.
Live ~30K fixed-point busts (about 80 events): no in-app cause in the rig. Best explanation (docs, unverified live): OpenRouter serves requests of one conversation from different upstreams (Anthropic, Bedrock, Vertex): separate caches, and Opus 5.5 thinking blocks of one account are dropped on another, which moves the cached prefix to the first foreign block. Fix: OpenRouter session_id hagent-<agent ID> (sticky from the first request). Verification without code: provider_details.downstream_provider of each response in the snapshot and compacted-steps.jsonl of a busting turn.
Validation: tests/test_code_cache_prefix.py (5 tests; 2 fail on the old code), test_code_reset updated; 892 tests of the touched areas passed (one unrelated timing flake in test_code_chat passed on rerun); ruff and mypy clean on touched files.

Live 2026-12-07 after 0.5.62 (11:10-15:09 UTC): 28 CacheBustWarnings in 545 OpenRouter calls (5.1%), about 2.04M tokens re-sent. 0.5.60 (06:27-09:50): 26 in 311 (8.4%). 0.5.61: 2 in 185 (1.1%). No session_id errors. The fixed read point stays (34,318 / 34,7xx / 17,410). 14:22-14:29: 14 consecutive requests read exactly 34,318 while the prefix grew, so content after that point changes on each request (upstream switching would give some hits). Next: log per-message hashes of consecutive requests at a bust to find the changing part. Separate bug: turn 815 of the heating agent failed at 13:29:47 with ValidationError, a partial JSON line in the event log during the idempotency-key check.

Correction from the provider calls of Climate Fusion turn 821 (14:14-14:30, $25.98, 162 calls): the misses fit two or more upstream caches, not an in-place change. Calls 63-73: each miss reads exactly the prefix that a non-adjacent earlier call established (69 reads 115,389 = call 64 input 111,484 + its output; 71 reads 173,836 = call 68; 73 reads 210,590 = call 70), and the calls in between hit each other. Calls 111-113 read 34,318, then call 114 reads 108,811 = call 113's prefix. An in-place change cannot give these hits. So the session_id in 0.5.62 does not keep the upstream. The inspect data has no upstream name (OpenRouter returns it in the response, hagent does not record it). Only the newest request snapshot of a turn is kept, so the request bodies cannot be diffed after the fact. Also seen: two automatic resets within 71 s (calls 62 and 74), the history grew about 18K tokens per request in between.

2026-12-08 backlog review: cache busts continue with the Anthropic pin (TASK-198). Since 2026-12-07 17:00 UTC: 60 busts in 922 follow-on calls; about 4.9M tokens rewritten (about 37 of 82 USD). On a big miss the read falls back to a fixed prefix (34,320 or 39,591 tokens). Calls alternate between 59 and 60 uncached tail tokens; the 59-token calls miss. Suspect: breakpoint placement with tool-result collapse and the 20-block lookback, or a mid-turn note that changes an earlier block.

2026-12-08 backlog review: back to To Do: the shipped fixes and the Anthropic pin did not stop the busts (see the note above), so the task needs more work, not only observation.

2026-12-08 backlog review: correction: In Progress, label observing. The next step waits for more live call data (cache reads and writes per call) to pin down the remaining busts before more work.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-12-18 22:25
---
Archived on 2026-12-18 by TASK-255: hagent runs machine agents only. The operator removed the code harness, the pipeline harness and the knowledge stores.
---
<!-- COMMENTS:END -->
