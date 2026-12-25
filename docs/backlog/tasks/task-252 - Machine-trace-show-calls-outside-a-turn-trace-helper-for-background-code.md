---
id: TASK-252
title: 'Machine trace: show calls outside a turn; trace helper for background code'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-14 03:21'
updated_date: '2026-12-25 21:07'
labels:
  - machine
  - frontend
dependencies: []
ordinal: 370000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Machine agents with background code (loops, persistent sub-agents, services in the machine) make channel calls without traceparent. The app records them (provider_calls / tool_audit with trace_id NULL) and trace_api returns hourly 'outside' counts, but the trace panel never shows them, so these calls are invisible. Observed: one live machine agent made ~40,000 untraced ha.get_state calls in one hour. Design-machine section 13 and 5.11.4 already define the 'outside a turn' group per hour; implement it fully, and make it easy for background code to start its own turns.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The machine trace panel lists 'Outside a turn' groups per hour (model calls, cost, HA calls) next to the turns, newest first
- [x] #2 hagent_machine gets a context manager (and decorator) that starts a new agent-started trace with a name, so a background loop iteration or sub-agent run becomes its own turn; channel and HA API calls inside it carry its traceparent
- [x] #3 The default agent instructions and the machine template docs tell background code to use it
- [x] #4 docs/api.md and design-machine updated; tests prove untraced records of another agent never show
- [x] #5 Opening an hour shows its untraced records: model calls with model, tokens, cost, status and error (no messages: the app stores messages only from trace spans; decision 2026-12-16), and HA calls grouped by tool and target with count, first and last time; paged, with bounded answer size
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. App: trace_view.outside_hour() reads one UTC hour of untraced records of the agent: model calls (record shape of the trace route, id cursor) and HA calls grouped by tool and target (count, errors, first and last time, offset pages). New route GET api/agents/{id}/machine/outside/{hour}. Turn list computes outside only on the first page.
2. Frontend: TracePanel lists 'Outside a turn' hour rows between the turns, newest first (no type or search filter). An open hour shows model calls with TraceTimeline record facts and the HA call groups with paging.
3. machine-agent: hagent_machine.new_turn(name) context manager and decorator (sync and async). New trace ID; with OTel a root span in an empty context. trace_headers() helper.
4. Docs: api.md, design-machine 3.5, 5.11.4, 13, 18; instructions.md; image version 8; changes/TASK-252.md.
5. Tests: scope test (other agent never shows), route tests, library tests, panel vitest.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Build (branch outside-turn, commits 93a49491 and 1f394e82):
- App: trace_view.outside_model_calls and outside_ha_calls read one UTC hour. Routes GET api/agents/{id}/machine/outside/{hour}/model_calls (id cursor) and .../ha_calls (groups of tool and target, offset pages, 50 by default, at most 200). The target comes from the request JSON (entity, entity_ids, statistic_ids, path, or service and target), cut to 200 characters. The turn list counts the outside hours only on its first page and clips them to since and until.
- Measured: the group query of one hour with 40,000 untraced ha.get_state rows takes about 60 ms (in-memory SQLite).
- Frontend: TracePanel shows 'Outside a turn' rows between the turns, newest first; hidden with a search or a type filter; the first turn opens by itself, never an hour. OutsideHour shows the model calls with TraceTimeline and the HA groups with paging.
- AC 2 is not checked: an untraced model call has no span, so the app has no prompt or reply of it. The hour view shows model, tokens, cost, status and error only. The panel and the docs say so. The rest of AC 2 (groups, paging, bounded answers) is built and tested.
- machine-agent: hagent_machine.new_turn(name) (NewTurn: with, async with, decorator for sync and async functions) and trace_headers(). With the OTel SDK it sends a root span in an empty context, so it never joins the trace of an inbox item. A process with no tracer provider gets a BatchSpanProcessor with the OTLP exporter at the first new_turn when OTEL_EXPORTER_OTLP_TRACES_ENDPOINT is set; OTEL_SDK_DISABLED=true stops it. The library changes no other HTTP client.
- Docs: api.md, design-machine 3.5, 5.11.4, 13, 18.1, 18.7, 18.9 (new part 'Calls outside a turn'), instructions.md. Default image version 8. changes/TASK-252.md.
- Tests: app test_machine_traces.py (131 passed, with the test that another agent's untraced records never show), structure tests and test_api_doc (177 passed with the trace and default agent tests), machine-agent all tests (329 passed), frontend vitest machinePanels.test.tsx (19 passed), tsc, eslint, prettier, ruff, mypy on the changed files.
- Not done: the turn list does not show the root span name of an agent turn (it shows 'Started by the agent'); the name shows in the timeline.

Review fixes (advisor pass):
- The database cuts the target to 200 characters before the GROUP BY (substr), so long targets of the agent are not sorted in full and two groups never share a shown key.
- design-machine 19.4: a template agent continues inbox items with trace_context(item) and starts its own work with new_turn(name). This is the template doc of AC 4. 3.5 now says that new_turn uses the OTel SDK and exporter when they are there. 5.11.4: code with a tracer provider of its own must set it before the first new_turn; a turn shows in the list also without a span.
- The image bump matches earlier bumps (pins.env only).
- Also ran machineShell.test.tsx and machineTabPanels.test.tsx (45 passed) and strict mypy on test_machine_traces.py (clean). test_machine_traces.py and test_api_doc: 132 passed.
- Measured outside_hours (24 h count) on a file database with the real schema: 96,000 untraced tool_audit rows take about 80 ms (warm). The live agent of the brief writes about 960,000 rows a day, so about 0.8 s for each first page of the turn list. This cost existed before; this change removes it from the next pages. Follow-up for the lead: a partial index tool_audit (agent_id, created_at) WHERE trace_id IS NULL, or a short cache of the hour counts.

Decision 2026-12-16 (Cameron): the app does not store prompt or reply text of untraced model calls. Background code that needs full traces uses new_turn. AC 2 reworded to match.

Merged d7da1e0f; full check passed (app 8226, frontend 1182, machine-agent 329, integration 133+21). Deployed to the VM 2026-12-16 00:23 UTC (rollback-pre252, /var/lib/hagent.bak-252). Live check: outside/{hour}/ha_calls returns groups for the Climate agent; turn list returns outside hours. Open: browser check of the hour view; optional partial index on tool_audit (agent_id, created_at) WHERE trace_id IS NULL if the first page gets slow.

2026-12-25 backlog review at 6339f742. All criteria were checked. test_machine_traces.py, machinePanels.test.tsx and the machine-agent tests pass. This review did not check the hour view in a browser.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The trace panel shows the calls outside a turn for each hour, and new_turn starts a turn for background code. App, library and panel tests prove the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
