---
id: TASK-197
title: >-
  Code turns: the cached prefix moves early in the history and re-sends ~200K
  tokens uncached
status: To Do
assignee: []
created_date: '2026-12-07 10:18'
labels:
  - bug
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
- [ ] #2 Fix: consecutive requests within a turn are prefix-stable except at deliberate resets and documented events
- [ ] #3 Fix: the first request of a turn after a complete turn, inside the cache window, extends the cached prefix of the previous turn's last request
- [ ] #4 A regression test asserts prefix stability across requests and across two turns
- [ ] #5 Live: CacheBustWarning count drops; report the count over 6 h after deploy
<!-- AC:END -->
