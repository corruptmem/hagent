---
id: TASK-254.3
title: 'Agent access: radio scope, tools, triggers and client library'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-18 15:33'
updated_date: '2026-12-25 21:07'
labels:
  - radio
  - app
dependencies:
  - TASK-254.2
parent_task_id: TASK-254
ordinal: 376000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Machine agents read the radio store through new machine channel routes, with a `radio` scope of their own in the definition. The routes list scanners, list devices (with filters on last seen, resolved identity, manufacturer, scanner and area), read one device in full, and read RSSI history per scanner (raw or per minute). A code-agent repository that runs in a machine (TASK-241.1 runner) gets the same reads through a client library module over the channel. Triggers can fire on derived radio events: a new device, a device gone, a resolved identity seen or gone. A trigger never fires once per advert.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each radio route passes the runtime scope check; a test proves that a call without the radio scope never reaches the store
- [x] #2 Results stay under the channel response limit; long results are cut and say so (`truncated: true`)
- [x] #3 The client library module gives a repository in a machine the same reads through the runner
- [x] #4 Event triggers support the derived radio events with debounce; a test proves that a burst of adverts gives one fire
- [x] #5 docs/design-machine.md and docs/api.md describe the scope, the routes and the triggers
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Definition: add the group radio to TOOL_GROUPS (default off). The machine path reads tools.radio (MACHINE_SHOWN_FIELDS).
2. Tools: tools/radio_tools.py with radio.list_scanners, radio.list_devices, radio.get_device, radio.get_history. authorize checks the group and the arguments before any store access. Results are cut under the limit with truncated: true. Raw history has a range cap.
3. Machine channel: GET /radio/scanners, /radio/devices, /radio/devices/<address>, /radio/history. Each route runs the same authorize-then-run path with the origin machine.
4. Runner: Transport maps radio.* to the channel routes. Regenerate the client library (hagent.radio and _models).
5. Triggers: an event trigger with radio_events (kinds) and the filters identity and address. The scheduler subscribes to RadioStore.subscribe_events and uses the existing debounce path. Runner agent.toml radio triggers need a channel feed (TASK-254.4): open point.
6. UI: a radio row in the machine permissions panel. Docs: design-machine section 5, section 5.9, section 20.3; design section 8 and 12; api.md; changes/TASK-254.3.md.
7. Tests: a scope test for each tool and each route with a store double that raises; a burst test with one delivery; runner transport test.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch radio-tools, commit a56a007e (builder, 2026-12-18).

- Followed the task text on main (machine channel routes), not the older brief text (an in-app tool group only). The build has both layers: radio.* tools in the executor, and /radio channel routes that run the same tools with the origin machine. So one authorize-then-run path holds the scope check.
- Scope: tools.radio, a boolean, off by default. A sub-agent can have it only when its ancestor has it (bounds.py inherited groups).
- Store reads use only the read interface of RadioStore. No change to store.py, reader.py or schema.py.
- Triggers: app scheduler event triggers with radio_events (device_new, device_gone, identity_seen, identity_gone) and the filters identity and address. The scheduler subscribes to RadioStore.subscribe_events. The index event type is hagent.radio, which no HA event_type spec can name.
- Open: the runner has no radio triggers in agent.toml (no channel feed of radio events). An app trigger reaches a machine agent through the inbox. TASK-254.4 can add the feed.
- Lead note of the TASK-254.2 fix round: the tools pass the new gap reasons and the event fields (reason restart, last_seen) through unchanged. present() is not used yet. The history row cap (10 000) is below the new store maximum (50 000).
- Checks: test_radio_tools.py 21 passed; test_radio_triggers.py 10 passed (burst of 80 device_new events in 40 writes gives one delivery with count 80); structure tests and touched tests 648 + 418 passed after the fixes; runner tests 102 passed; machine-agent ruff and mypy clean; app ruff and mypy on the changed files clean; frontend tsc, eslint, prettier clean, machinePermissionPanels.test.tsx 29 passed.

Fix round 1 (2026-12-18), branch radio-tools, rebased onto the fixed store (radio-store 1b2bcda8). The rebase had no conflicts. app.py keeps the link_state wiring and the two radio lines.

- I-1: moved the item spec checks (SPEC_CHECKS, TimeTriggerSpec, EventTriggerSpec with the radio fields, RADIO_EVENT_TYPE, the radio scope check) to scheduler/specs.py. They stay when the self tools go (TASK-255). Design-machine 5.12: machine agents declare radio triggers in agent.toml; TASK-254.4 builds the feed and that support.
- I-2: row limits from the result budget (500 minute rows, 800 raw rows). The auto bucket counts the pairs and keeps pairs x buckets inside the limit. rssi_mean has one decimal place. Test: test_three_pairs_over_six_hours_with_the_defaults.
- I-3: quiet-period debounce for radio triggers (each event moves the timer; maximum wait 10 debounce periods, at least 60 s). Filters first and reasons. Floor of 60 s for device_new and device_gone without identity or address. Tests: test_a_stream_longer_than_the_window, test_a_quiet_period_gives_one_fire, test_the_debounce_floor_of_an_unfiltered_trigger.
- I-4: GET /self texts for the five /radio paths; radio in the index test.
- M-1 (store change): the gone sweep waits while the link is down; at link-up each present device gets one gone_after_seconds. Test: test_link_down_holds_the_gone_sweep.
- M-2 to M-8: fixed. M-5 is fixed in the tool (next_since, the last time of a cut history is left out), not in reader.py.
- New: radio.list_present, GET /radio/present and hagent.radio.list_present.
- Checks: touched tests, structure tests and runner tests pass; ruff and strict mypy clean on the changed files.

2026-12-25 backlog review at 6339f742. All criteria were checked. test_radio_tools.py, test_radio_triggers.py and the runner tests pass. The code is in the live revision 78d11480.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Machine agents read the radio store through /radio routes with their own scope, and triggers fire on derived radio events. The tests prove the scope refusal and one fire for a burst.
<!-- SECTION:FINAL_SUMMARY:END -->
