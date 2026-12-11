---
id: TASK-210.22
title: 'Machine agent screen: chat and side panel shell of the new design'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 00:14'
labels:
  - machine
  - frontend
dependencies:
  - TASK-210.16
parent_task_id: TASK-210
priority: high
ordinal: 303000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Rebuild the machine agent screen to the design boards 'Machine agent' and 'Machine agent – /files panel'. The chat shows operator messages, wakes (trigger, schedule) with time and cost, grouped steps and agent text. Slash commands open a docked side panel; agent text links each known /command to its panel. The header shows the agent state and a pins button ('3 pins', red when one pin is critical) that opens /pins. Question, approval and critical cards have one small header line with an icon and '· pinned', which opens /pins. The side panel is docked at the right, has a glass background, an icon and the panel name in its header, and a round close button. The design is the board 'Machine agent' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The slash command list offers files, status, trace, skills, permissions, subscriptions, outputs, brief, budget, logs, inbox and pins; each opens its panel (test)
- [x] #2 A /command in agent text is a link that opens that panel (test)
- [x] #3 The pins button shows the count of open pins, is red when one is critical, and opens /pins; each 'pinned' label also opens /pins (test)
- [x] #4 Question, approval and critical cards match the design: small header line with icon and '· pinned', main text below
- [x] #5 The screen works on a phone width: the panel covers the chat and closes with the close button
- [x] #6 Panels with no data source yet show an empty state, not an error
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Registry: one list of the 12 panels in frontend/src/harnesses/machine/panels/registry.ts. One entry holds the command, the name, the icon and the content. The slash list, the command links, the panel header and the empty state read it. A later task changes only the content of its entry.
2. Shell: the machine chat view owns its layout. The chat column and the docked panel are siblings. The panel state is the search parameter ?view=, so the Back button works and the top bar button can open /pins. Shared code gets generic hooks only (panel names and a top bar part of a harness).
3. Entries: wake separators with the time and the cost of the turn, grouped steps, agent text with no bubble, operator bubbles. Question, approval and critical cards as on the board. Keep part selection, dry run, grant effects and the note of an approval.
4. Command links: the Markdown component takes an optional set of words. A known /word in plain text becomes a button that opens its panel. Code, paths and unknown words stay text. A link never does an action.
5. Pins button: count of the open pins, red when one is critical. The pin object of the app gets the field 'critical', because the chat pages can miss an old message. No new route.
6. Panels with data now: brief, budget, permissions, subscriptions, outputs, skills, inbox, pins, trace, status, files (versions). Logs shows an empty state.
7. Screenshot harness: a permanent machine agent with each kind of entry. Screenshots at 1440 and 390 px, dark and light.
8. Tests for the criteria, the focus and the phone layout. Fragment changes/TASK-210.22.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The shell, the cards and the panels are built. `panels/registry.ts` is the one list of the panels. TASK-210.23 to 210.29 set `content` of an entry there.

The app gives each pin the field `critical`. The pins button needs it, because a pin can be older than the loaded chat. No route is new.

/logs has no data source. It shows an empty state. The other panels show the views that existed.

Two commands of the old list are gone for a machine agent: /knowledge (it has no knowledge stores) and /compact (it keeps its own history).

Checks: `npm run check` passed with 803 tests. The touched Python tests and the structure tests passed (83). ruff and mypy passed on the changed files. Screenshots at 390 px and 1440 px, light and dark, were compared with the board.

A critical message shows red only when the definition has `machine.notify_critical`. This is true for the pin, the pins button and the card in the chat. Without the permission, an agent cannot make the screen red.

2026-12-10 lead: looked at the screenshots, merged into main. For the look task (TASK-231.7): the Reply button of a critical card is amber and not red; the controls of the message box wrap on a phone.

2026-12-10 lead: full check of main f34c38d0 green (6426 app, 804 frontend, 132 + 21 integration, 211 agent tests). Pushed. Not on the VM yet: it goes there with the new look (TASK-231.7).

2026-12-11 lead: Released on the VM on 2026-12-11 (main f6cd1ddf, app 0.6.0). Opened the chat of a real machine agent at 1440 and 390 px: no console error and no overflow.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
New chat, cards, pins button and 12 side panels of a machine agent. Verified by machineShell.test.tsx and test_machine_chat.py (full check green), by the screenshots of 17 screens, and in a browser on the VM. /logs has no data source yet.
<!-- SECTION:FINAL_SUMMARY:END -->
