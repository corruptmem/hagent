---
id: TASK-79
title: Shadow agents read their own would-be writes
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-30 23:01'
updated_date: '2026-11-30 23:06'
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
- [ ] #1 In shadow mode, ha.get_state (single and bulk) returns the agent's last would-be value for an entity it wrote, and marks the state as a shadow value
- [ ] #2 The overlay maps the common write services to the state or attribute they set (input_number/input_select/input_boolean/input_text set and toggle services, switch/light/fan turn_on and turn_off, climate set_temperature and set_hvac_mode); other services leave the live value and the read says so
- [ ] #3 The handle() invocation context and any state snapshot given to code use the same overlay
- [ ] #4 Live-mode agents and other agents never see another agent's shadow values; a test proves it
- [ ] #5 The overlay ends when the mode changes to live, and a test proves that the first live run reads the real HA value
- [ ] #6 docs/design-code-first.md section 16 and docs/api.md describe the overlay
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
