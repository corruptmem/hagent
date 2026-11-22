---
id: TASK-41
title: Expose last_reported of HA states to agents
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-22 12:52'
updated_date: '2026-11-22 13:12'
labels:
  - feature
dependencies: []
priority: medium
ordinal: 44000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
HA records last_reported each time an entity reports, also when the value stays the same. hagent's state cache and HA tools give agents only last_changed and last_updated, which move only when the value or attributes change. A sensor that reports on change only (most room thermometers) then looks stale after a quiet hour, and an agent cannot tell a live but steady sensor from a dead one that still shows its old value. Keep last_reported in the state cache (from the initial state load, state_changed events and HA state_reported events) and return it from the HA read tools and wherever agents see entity states.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 ha.get_state, ha.find_entities (where it returns states) and the input values shown to agents include last_reported; docs/api.md and docs/design.md describe the three timestamps and when to use each
- [x] #2 Rule templates can read last_reported (for example states.<entity>.last_reported) in the sandboxed template environment, with a test
- [x] #3 The subscription and scheduler logic is unchanged: state_reported events do not trigger subscriptions or count as changes
- [x] #4 Tests with a fake HA cover the load, both event kinds, ordering, and the tool output; an out-of-scope entity still never reaches the agent
- [x] #5 The state cache stores last_reported for each entity from the initial load and from state_changed events, and keeps it current with a periodic get_states refresh (HA does not let a WebSocket client subscribe to state_reported without a filter); a report never moves the time back and a refresh never changes the state or triggers subscriptions
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Prove the source: HA Core refuses a WebSocket subscribe_events for state_reported (Event filter is required). Record the evidence. Do not subscribe; a refused subscribe on connect makes the client reconnect in a loop.
2. State: add last_reported (default last_updated when HA omits it).
3. StateCache: state_changed keeps the later last_reported when last_updated is equal; a report_event path for state_reported event payloads (only last_reported moves, only when last_updated matches, never back); a periodic get_states refresh (states.report_refresh_seconds, default 60, 0 turns it off) that moves only last_reported, skips during a reload, writes nothing to the database.
4. Tools: ha.get_state and ha.find_entities return last_reported.
5. Agent prompt: keep inputs (entity -> value) unchanged for rules and backtests; add an Input times line (last_changed, last_reported) from a new TurnInput field.
6. Rule templates: TemplateState.last_reported, also through the render pool tuple.
7. Tests with the fake HA; docs/api.md and docs/design.md describe the three timestamps.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Finding: HA Core refuses a WebSocket subscribe_events for state_reported. Evidence: a probe against HA Core 2026.10.4 (pytest-homeassistant-custom-component, hass_ws_client) got {success: false, error: {code: home_assistant_error, message: 'Event filter is required for event state_reported'}}. HA Core 2026.11.1 has the same check in EventBus.async_listen, and the WebSocket handler passes no filter. HA also leaves state_reported out of match-all subscriptions, and subscribe_entities carries no last_reported. A refused subscribe on connect makes HAClient close and connect again in a loop (HAClient._on_connect), so the app must not subscribe.

Decision (conservative): the state cache reads get_states again every states.report_refresh_seconds (default 60, 0 turns it off). The refresh moves only last_reported, only when last_updated matches the cache, never back, skips during a load and writes nothing to the database. StateCache.report_event applies a state_reported event payload (held during a load like state_changed), ready for a future source such as the integration. The fake HA now refuses the state_reported subscribe like HA Core and moves only last_reported on a same-value set_state.

Decision: inputs keep the shape entity -> value, because rules, Python rules, templates and backtest replay read it. The prompt gets a separate 'Input times' line (last_changed, last_reported) from TurnInput.input_times. ha.get_history keeps HA's own fields (HA history has no last_reported). The scheduler is unchanged: it never sees reports.

AC1 stays unchecked: the cache handles state_reported events (tests), but live HA never delivers them to the app; the refresh replaces them with up to 60 s delay.

Validation: mise run check passed (1744 app tests passed, 5 skipped; integration tests, mypy and frontend checks passed). New tests: test_state_cache.py (load, default, report_event, ordering, held reports, no subscribe, refresh, refresh interval), test_tool_executor.py::test_read_tools_return_last_reported, test_rule_templates.py::test_templates_read_last_reported, test_rule_render_pool.py (worker), test_router_test_api.py::test_the_prompt_shows_the_input_times, test_scheduler.py::test_a_report_with_the_same_value_triggers_no_subscription.

Lead: AC on state_reported subscription replaced (HA Core refuses an unfiltered state_reported subscription over WebSocket: 'Event filter is required for event state_reported'). The periodic get_states refresh (states.report_refresh_seconds, default 60) meets the intent; test_state_cache.py covers load, refresh, ordering and no subscription. Lead re-ran mise run check: app 1744 passed, 5 skipped; frontend 212; integration 43+10.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-22 13:09
---
Proposed follow-ups (not created). 1: Forward state_reported events through the integration link, coalesced per entity. HA Core lets the integration listen with an event filter. This is the only way to meet AC1 with live events; StateCache.report_event is the seam for it. 2: Backtest trials build TurnInput without input_times. Trial prompts then lack the Input times line that live prompts have. Pass the recorded times to close this small gap.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added last_reported to the HA state cache, ha.get_state, ha.find_entities, rule templates and the prompt (new 'Input times' line; inputs unchanged). HA Core refuses a WebSocket subscription to state_reported, so the cache refreshes last_reported from get_states every 60 s (states.report_refresh_seconds) instead; report_event handles state_reported payloads for a future source. docs/api.md ('HA state times') and docs/design.md 13.2 describe the three times. Verified with new fake-HA tests and mise run check. AC1 open: live state_reported events cannot reach the app; follow-up proposed: forward state_reported through the integration link, coalesced.
<!-- SECTION:FINAL_SUMMARY:END -->
