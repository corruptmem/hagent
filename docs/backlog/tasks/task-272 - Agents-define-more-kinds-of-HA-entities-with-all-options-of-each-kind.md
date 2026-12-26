---
id: TASK-272
title: 'Agents define more kinds of HA entities, with all options of each kind'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-26 00:55'
updated_date: '2026-12-26 02:45'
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
- [x] #1 An agent makes, changes, reads and removes each new input and output through the channel and hagent-cli, on its own device or on a managed device
- [x] #2 A change of one field of a climate or fan entity keeps the other fields; waiting changes merge with no lost field, and a report of the agent never overwrites a target that a person set
- [x] #3 Each change of a to-do item reaches the agent, and a write of the agent never removes an item that a person added in the meantime with no sign
- [x] #4 Each event fires one time in HA and in order, also two equal events in a row; no event fires again after a restart or a reconnect; an event that HA cannot get gives the agent an error
- [x] #5 An image reaches HA from the app with a size limit and a check of its content; SVG and other content are refused; the bytes are not in the snapshot or the history
- [x] #6 A table in the documents lists each option of each HA entity kind that hagent offers, as supported or as left out with its reason; each option marked supported has a test
- [x] #7 The app checks each value and each option and never trusts the integration or the agent; limits bound each kind, and a text pattern cannot block the app or HA
- [x] #8 A new app with an older integration, and an older app with a new integration, keep the existing entities working
- [x] #9 The outputs panel shows each new kind on a phone, and docs/link.md, docs/api.md, docs/design-machine.md and a decision record describe the change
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Verification:
- mise run check on the merged branch (c0a5bd87): app 5287 passed and 98 skipped, integration 383 (HA 2026.10.4) and 242 (HA 2026.11.1), web 893, hagent-cli 82, ruff, mypy, clippy and formats clean. After it, only one help text changed, with its own checks.
- The 241 tests of tests_ha2611 at cd20e157 pass on HA 2026.12.3.
- A real HA server 2026.12.3 with the real app and a simulated agent: 93 checks passed with each new kind. After a restart of HA, each entity had the same state, and no event fired again.
- An independent review joined the real app and the real integration, in two rounds. Round 1: one blocker and five other faults, all fixed. Round 2: no new fault above minor.
- The panel: screenshots at 390 and 1440 px with example data.
Not checked: a real machine with a real agent, and the look of the entities on an HA dashboard.
Known, minor: the warning for an uptime sensor says that an older integration does not show it, but it shows as unknown while it has no value.

Correction and more evidence (2026-12-26):
- The restart of the trial HA: 25 of 26 entities had the same state. The time of the event output moved by 0.02 s, because the entity then shows the time of the app. No trigger was active during this restart. The proof that no event fires again is the reload and reconnect probe of the reviewer and the tests of both parts.
- The option table: each supported option has a test in the app or in the integration (a search by option name), and the 93 checks in a real HA use most of them.
- The panel with the real app from main, the login on, and Chrome at 390 and 1440 px: each new kind shows, the picture loads through its management route, no sideways scroll, and no API answer to the page had the password text.
- Own writes: the channel does not register the context of an output write. An agent that subscribes to its own output can wake itself. This is older than this task.

Deployed on 2026-12-26: the integration at 02:34 UTC, the app at 02:38 UTC. The app was down 72 s. The link of HA came back at 02:43 UTC: HA connected while podman held the port before it forwarded it, and that connection hung until the client timeout of 5 minutes. After that, all entities of the agents updated.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Machine agents make date, time, datetime, climate, fan and to-do inputs, and event, image, device tracker, read-only fan and read-only to-do outputs. The existing kinds got the missing options of HA. docs/ha-entities.md lists each option, with the reason for each one that is left out. Climate and fan take patches, a to-do list takes operations, an event has its own link message, and HA gets the bytes of an image with a command. Link revision 21. Not deployed: the integration in HA must change first, with a restart of HA, and then the app.
<!-- SECTION:FINAL_SUMMARY:END -->
