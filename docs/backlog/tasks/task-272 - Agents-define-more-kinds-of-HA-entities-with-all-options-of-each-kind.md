---
id: TASK-272
title: 'Agents define more kinds of HA entities, with all options of each kind'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-26 00:55'
updated_date: '2026-12-26 00:56'
labels:
  - machine
  - integration
  - cli
  - web
dependencies: []
references:
  - docs/link.md
  - docs/decisions/2026-11-26-let-agents-define-their-own-output-entities.md
priority: high
type: feature
ordinal: 439000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request of 2026-12-26. A machine agent can make only five kinds of input and two kinds of output. It cannot show a date, a thermostat, a fan, an event, an image, a to-do list or a tracker. The kinds that exist also lack options of HA. This task adds date, time, datetime, climate, fan, event, image, todo and device_tracker, each as an input or an output where HA supports it, and the missing options of the existing kinds.

Directions. Input: date, time, datetime, climate, fan, todo. Output: sensor with the device class date or timestamp, event, image, device_tracker, read-only fan, read-only todo. HA has no read-only time of day. The HA action climate.set_hvac_mode has no feature gate, so a read-only climate entity would show a control that always fails.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent makes, changes, reads and removes each new input and output through the channel and hagent-cli, on its own device or on a managed device
- [ ] #2 A change of one field of a climate or fan entity keeps the other fields; waiting changes merge with no lost field, and a report of the agent never overwrites a target that a person set
- [ ] #3 Each change of a to-do item reaches the agent, and a write of the agent never removes an item that a person added in the meantime with no sign
- [ ] #4 Each event fires one time in HA and in order, also two equal events in a row; no event fires again after a restart or a reconnect; an event that HA cannot get gives the agent an error
- [ ] #5 An image reaches HA from the app with a size limit and a check of its content; SVG and other content are refused; the bytes are not in the snapshot or the history
- [ ] #6 A table in the documents lists each option of each HA entity kind that hagent offers, as supported or as left out with its reason; each option marked supported has a test
- [ ] #7 The app checks each value and each option and never trusts the integration or the agent; limits bound each kind, and a text pattern cannot block the app or HA
- [ ] #8 A new app with an older integration, and an older app with a new integration, keep the existing entities working
- [ ] #9 The outputs panel shows each new kind on a phone, and docs/link.md, docs/api.md, docs/design-machine.md and a decision record describe the change
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. One contract for the app and the integration: patches for climate and fan, operations for to-do lists, an own link message for events, a command for image bytes, link revision 21.
2. App and hagent-cli (branch ha-entities-app): shared layer with date, time and datetime; options of the existing kinds; climate and fan; todo; event and device_tracker; image; documents.
3. Integration (branch ha-entities-integration), at the same time, from the same contract, on HA 2026.10.4 and 2026.11.1.
4. Web panel (branch ha-entities-web), after the app has the data forms.
5. Merge, an independent review of the diff, one full check, a test with a real HA.
6. A deployment, the copy of the integration to HA and the HA restart need the approval of the operator. The integration goes first.
<!-- SECTION:PLAN:END -->
