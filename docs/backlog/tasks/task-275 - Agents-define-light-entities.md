---
id: TASK-275
title: Agents define light entities
status: Done
assignee: []
created_date: '2026-12-26 04:16'
updated_date: '2026-12-26 16:20'
labels:
  - machine
  - integration
  - cli
  - web
dependencies: []
references:
  - docs/ha-entities.md
  - docs/link.md
priority: high
type: feature
ordinal: 441000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request of 2026-12-26. A machine agent can make a fan or a thermostat in HA, but no light. A light is an input: a person or an automation controls it in HA, and the agent gets each change and does the work, for example for a lamp that HA does not know or for a group with its own logic.

There is no light output. HA has no feature gate for light.turn_on, so a read-only light would show a control that always fails (the same reason as for climate).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An agent makes, changes, reads and removes a light through the channel and hagent-cli, on its own device or on a managed device
- [x] #2 Each colour mode of HA, brightness, the colour temperature range, effects, transition and flash work, or the option table gives the reason why not
- [x] #3 A change of one field keeps the other fields; waiting changes merge with no lost field; a light that goes on again gets its last brightness and colour
- [x] #4 The app checks each value and each option and does not trust the integration or the agent
- [x] #5 An older integration and an older app keep the existing entities working
- [x] #6 The outputs panel shows a light on a phone, and docs/ha-entities.md, link.md, api.md, design-machine.md and hagent-cli.md describe it
- [x] #7 A real HA server with the real app and integration proves the light from the action to the inbox item and back
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. App: entities/light.py (value, patch, action), LightSpec, item field action, merge rule, revision 22 for each item.
2. Integration: light.py, revision 22, tests on HA 2026.10.4, 2026.11.1 and 2026.12.3.
3. hagent-cli: flags of input set, help, tests, docs/hagent-cli.md.
4. Web: types, row, fixtures, help, screenshots.
5. Documents and docs/changes/TASK-275.md.
6. A real HA 2026.12.3 with the real app and integration; also the integration of main (revision 21).
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on the branch light-entities, not merged and not deployed. A real HA server 2026.12.3 with the real app and a simulated agent: 55 checks passed (each action, each color mode, a group of two lights, the write of the agent, a restart of HA). The integration of main (revision 21) with the new app: 12 checks passed; the climate, fan, switch and event stay, the light is absent, and the PUT warns with revision 22. Integration tests pass on HA 2026.10.4 (445), 2026.11.1 (303) and 2026.12.3 (303).

The new integration with the app of main (revision 21): 13 checks passed in the real HA. Fixed after a review: HA 2026.10.4 gives a negative white for a colour temperature out of the range of an rgbww light. The task stays In Progress until the merge, the full check and the deployment.

Fixed after the independent review: no effect shows as off when effects has off, so a scene can end an effect; the transition of a flash does not replace the one of a waiting change; the room of a light and of a fan counts the bytes of JSON; a new kelvin range moves the colour temperature to the nearest limit. The documents and the CLI help say that the agent writes a brightness and a colour after it makes a light.

Independent review: no fault that blocks. Its findings are fixed with tests or documented. The full mise run check passed at 54a54d8c, together with TASK-273 and TASK-274. Not checked: a real agent, a real lamp and the HA frontend.

Deployed on 2026-12-26: the HA integration at 16:13 UTC, the app at 16:17 UTC (commit d215b161). The app was down for 106 seconds. The link, the migrations and the entities are good after the change. No light and no connected program exists on the live system yet.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
An agent makes a light that a person or an automation controls in HA: brightness, each colour mode, colour temperature, effects, transition and flash. Link revision 22. There is no read-only light. Not deployed: the integration in HA must change too, with a restart of HA.
<!-- SECTION:FINAL_SUMMARY:END -->
