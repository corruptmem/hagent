---
id: TASK-79
title: Shadow agents read their own would-be writes
status: Done
assignee:
  - '@claude'
created_date: '2026-11-30 23:01'
updated_date: '2026-12-01 10:37'
labels:
  - code-first
  - shadow
dependencies: []
priority: high
ordinal: 118000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A shadow code agent reads the live HA value of each entity it would write. When a live agent controls the same entities, the shadow agent sees the live agent's values and never its own. An agent that plans in steps from the current value (for example a flow temperature that moves 3 degrees per run) then makes the same one-step change on every run, writes the same value again and again, and never shows its own control loop. Seen live on 2026-11-30: the heating code agent always read 65 (set by the live agent) and wrote 62, so the comparison showed a constant offset of 3. Fix in the product, for every shadow agent: each read tool returns a shadow overlay for the entities that the agent has would-be written. The overlay holds the value that the write would set (state or attribute, per service), with its time, and it ends when it is older than a limit or when the agent's mode changes. See docs/design-code-first.md section 16.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 In shadow mode, ha.get_state (single and bulk) returns the agent's last would-be value for an entity it wrote, and marks the state as a shadow value
- [x] #2 The overlay maps the common write services to the state or attribute they set (input_number/input_select/input_boolean/input_text set and toggle services, switch/light/fan turn_on and turn_off, climate set_temperature and set_hvac_mode); other services leave the live value and the read says so
- [x] #3 The handle() invocation context and any state snapshot given to code use the same overlay
- [x] #4 Live-mode agents and other agents never see another agent's shadow values; a test proves it
- [x] #5 The overlay ends when the mode changes to live, and a test proves that the first live run reads the real HA value
- [x] #6 docs/design-code-first.md section 16 and docs/api.md describe the overlay
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New module tools/shadow_overlay.py: derive the overlay of one agent from code_shadow_writes (ha_write rows of ha.call_service), only rows since the start of the current shadow period (agent_versions) and not older than the age limit. Map the common services to state or attribute; mark other services as not applied.
2. ShadowLog implements the overlay read; new ToolEnv field shadow_overlay, wired in tools/component.py and the test harness.
3. Apply the overlay to read results only (ha.get_state single and bulk, ha.find_entities), before the projection. Never to the scope checks. Gate on the definition mode shadow, not on a dry run.
4. Code runtime: overlay data.latest of the invocation data for a shadow agent. changes stays the real event record.
5. Tests for each read path, unmapped service, other agents, shadow to live and back.
6. Docs: design-code-first 16, api.md, CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented in 9689d07.
- Overlay module tools/shadow_overlay.py (one place). ShadowLog.would_be_writes derives it from code_shadow_writes on each read: only ha.call_service rows of the current shadow period and of the last 24 h (DEFAULT_MAX_AGE). The shadow period comes from agent_versions (newest unbroken run of mode=shadow versions), so a change to live ends the overlay at once and a change back starts it empty. No in-memory copy; it survives a restart.
- Keyed by ctx.agent.id only. Applied when ctx.shadow and not dry_run; a live agent has no shadow period, so a live python.run gets none.
- Read paths: ha.get_state single and bulk (overlay before the attribute/time projection), ha.find_entities, and data.latest of the code runtime invocation data (ToolExecutor.shadow_latest). Scope, group and data-scan checks still read the real cache. data.changes, get_history and get_statistics stay real.
- Marker key shadow: at, service, applied; with applied: state, attributes, live. last_changed/last_updated get the write time. An unmapped newest write gives applied false with a note and the live value.
- Tests: app/tests/test_shadow_overlay.py (42): each read path, service map per AC2 service, fold order, unmapped, other live and shadow agents, test invocation, live switch (incl. first live run in a real worker), shadow-live-shadow, age limit.
- Docs: design-code-first 16, api.md Shadow mode, hagent/CHANGELOG Unreleased. get_state description extended; client ha.py and template uv.lock regenerated.
- mise run check passes (3848 passed).

Review fixes (138e27d): a write to an entity in another domain (for example a group) now gives an applied:false entry. The homeassistant.turn_on, turn_off and toggle services map for input_boolean, switch, light and fan. The SQL entity filter (json_each) runs before the row limit (MAX_ROWS). The runtime no longer adds a shadow_overlay_error key; it logs the error and keeps the live data. Wakes carry no entity states, so they need no overlay. mise run check passes: 3853 passed, 11 skipped.

Review fixes 2 (merge of impl2, then the fix commit):
- Merged impl2 into task-79. The TASK-79 CHANGELOG entry is in the single Unreleased list.
- S1: the app resolves a relative service (toggle, increment, decrement, select_next, select_previous) when it records the would-be write. It uses the overlay and live view of that moment (shadow.resolve_entries, shadow_overlay.resolve). The row stores the result in the column value as {"resolved": {entity: effect}}. A read uses the stored effect. A row without one (older rows) folds onto the live value of the read. A fault in the resolution logs and records the row without a resolved effect.
- S2: design-code-first 16 and api.md state the rule. The overlay value stays after a later real HA change for up to 24 h. The marker key live shows the real value. A test pins it.
- N3: HA refuses an input_number value out of min/max and an input_select option not in options. A would-be write with such a value keeps the earlier overlay value (marker refused true). With no earlier value, the read shows the live value (applied false, REFUSED_NOTE).
- N4: climate temperature attributes are floats.
- The test home has input_number.increment and decrement.
- Downstream: ha_write rows of relative services now have a non-null value. The frontend does not read shadow writes. api.md describes the new value form.
- Tests: test_shadow_overlay.py has 61 tests. mise run check passes: 3926 passed, 11 skipped; integration 57 + 10; frontend 464.

Correction: test_shadow_overlay.py has 57 tests, not 61.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Merged into impl2. Shadow agents read their own would-be writes (state, latest, find_entities) for mapped services; relative services resolve at record time; the overlay stays after a real HA change for up to 24 h with the live value in the marker; values HA would refuse keep the earlier overlay value.
<!-- SECTION:FINAL_SUMMARY:END -->
