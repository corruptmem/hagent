---
id: TASK-73
title: 'A nicer management UI, free of the HA look'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-30 00:10'
updated_date: '2026-11-30 01:36'
labels:
  - frontend
dependencies: []
priority: high
ordinal: 112000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request 2026-11-30: make the UX much nicer; the UI may deviate from the Home Assistant standards, the goal is something pleasant to use. Supersedes the HA-matching goal of TASK-25 and TASK-56 AC #3. Scope: all screens (agent list, agent screen with its tabs, chat, Code tab, invocations and traces, cost, knowledge, settings, approvals). Do a design pass first: a small design system (type scale, spacing, colour tokens for light and dark, components such as cards, tables, tabs, badges, code blocks, collapsibles, empty and error states), then apply it screen by screen. Keep the app usable at phone width inside the HA Ingress frame and in its own browser tab. Use the Playwright seed setup from TASK-56 for screenshots before and after in light and dark mode at phone and desktop width. Coordinate with TASK-71 (invocations of code turns) and TASK-72 (code agent chat transcript): build after both merge, and restyle their screens too. No new heavy dependencies without a reason in the notes.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A design system (tokens and shared components) exists in the frontend, documented in frontend/README.md, and every screen uses it
- [ ] #2 Screenshots before and after of every screen, light and dark, phone and desktop width, are in the task notes or a linked artifact
- [ ] #3 Navigation, chat, code view, invocations and cost read at a glance: the notes list the problems found per screen and how each was fixed
- [ ] #4 mise run check and the smoke test pass
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Harness (step 1, commit de26197): frontend/harness runs the real UI against a fake API in the browser (fetch and WebSocket replaced). Synthetic seed typed against src/api/types.ts: 6 agents (2 code agents, one in shadow mode, one off, one sub-agent), a 64-turn code transcript with thinking, tool calls, sub-agent calls and error wakes, a 34-commit repository with diffs and uncommitted changes, chat timelines of 160 and 60 entries, about 700 invocations over 14 days with traces and cost, 4 stores, 3 skills, approvals in each state, audit rows, schedules, rules and pipeline versions. harness/shots.mjs captures 41 screens at 390 and 1440 px, light and dark (164 PNGs). Reason for a fake API instead of the real app: code-agent turns need the bwrap sandbox, a Python 3.14 rootfs and a model that sends thinking parts. A typed seed is deterministic, and tsc checks it against the API types. Before capture: lead scratchpad ux/before.

Problems found in the before capture:
- All screens: the look copies the HA frontend (flat grey page, plain sidebar, light-blue pills). Weak hierarchy: page titles, card titles and table text are close in size. Dark mode has no clear surface steps. Dates show in US format with seconds (11/30/2026, 11:58:00 AM).
- Shell: at 390 px the top bar cuts the navigation (Inspect is half hidden under the Refresh button). The event status is small plain text ("connecting", "live").
- Agent screen: the tab bar takes 64 px with group captions. At 390 px only 4 of 11 tabs show. The header does not show the agent kind (code or pipeline), the mode (shadow) or the on/off state.
- Agents list: Copy and Delete are full buttons on each row (a red Delete on every row). No kind or mode. The enabled toggle is far from the name.
- Code chat (transcript): each tool call, thinking and prompt part is a full-width row of equal weight, so a long turn is a wall of rows. Each tool call has a green "ok" pill. The final reply has the same weight as the tool rows. A wake row (scheduled wake) is a bubble on the right, so it looks like a message of the operator.
- Pipeline chat: system rows (Assist, Event, Wake-up) show raw Markdown (**14.2 kWh**). The chat panel has a second border inside the page.
- Code view: the section buttons look like filter pills, not tabs. The code block has a heavy grey fill in light mode. At 390 px the commit view overflows by 282 px (long diff lines), and the commit list wraps each date onto two lines.
- Invocations: each row has two lines and a stretched path pill. The filter chips (Source, Path, Result) take three lines. "0 in · 0 cached · 0 out" on code rows is noise.
- Trace: each provider-call row is about 210 px tall. "Agent turn : ok" has a stray space. Inputs and Result use a heavy grey fill. Audit rows are a plain bullet list.
- Cost: six wide tables with nine columns. A summary tile shows a raw ISO time ("Total since 2026-10-31T12:00:00+00:00").
- Approvals: the list shows the tool, not the summary of the request. Long US dates.
- Knowledge store (390 px): upload, new file and open-by-path controls with long help text come before the files.
- Settings (1440 px): one 7,200 px column of forms with long help paragraphs. No section navigation. Fields stretch to the full width.
- Definition form: the same, one very long column.
<!-- SECTION:NOTES:END -->
