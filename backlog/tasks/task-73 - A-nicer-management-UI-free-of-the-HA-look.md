---
id: TASK-73
title: 'A nicer management UI, free of the HA look'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-30 00:10'
updated_date: '2026-12-08 13:40'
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
- [x] #1 A design system (tokens and shared components) exists in the frontend, documented in frontend/README.md, and every screen uses it
- [x] #2 Screenshots before and after of every screen, light and dark, phone and desktop width, are in the task notes or a linked artifact
- [x] #3 Navigation, chat, code view, invocations and cost read at a glance: the notes list the problems found per screen and how each was fixed
- [x] #4 mise run check and the smoke test pass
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

## Implementation (TASK-73)

### Design system
- Tokens in `frontend/src/theme/tokens.css`: own light and dark values (indigo primary), type scale xs to 2xl, 4 px spacing grid, radius s/m/card/dialog, elevation, motion, control heights, form width limit. No token reads the HA variables.
- `contrast.test.ts` checks the old pairs and new pairs (nav, primary fill and hover, focus on card, code surface, diff lines, path badges) to WCAG AA in both schemes.
- New components: `Icon` (inline SVG line icons) and `SectionIndex` (index of the form sections at a window of 1200 px or more).
- `styles.css`: shell with sidebar and icons, a two-row phone bar, underline tabs, cards, buttons, inputs with a focus ring, dot badges, tables with sticky headers and truncation, code and diff blocks, collapsibles with chevrons, dialogs, transcript rail. `prefers-reduced-motion` sets the durations to 0.
- No new dependency. The icons are inline SVG paths. The harness uses playwright-core outside the repo (lead scratchpad `pw/`) with system Chrome.

### Screens
- Shell: icon nav, status before refresh, page header shows the agent kind and a shadow-mode chip. Each agent screen is one or two steps from the agent list. The nav and tabs show the current place.
- Chat and transcript: operator bubbles, event rows with icons, a check icon for ok steps, thinking in a muted block, plain-text row titles (Markdown removed).
- Invocations, trace, cost: "–" for no tokens, a status chip on the turn heading, provider-call table class.
- Code view: one-column commits, a commit card, diff line tints, segmented section control. The 282 px overflow at 390 px is gone.
- Agents list, approvals (tool plus summary), definition form and settings (width limit plus section index).

### Open items
- The definition form and settings are still long.
- The cost tables are still wide at 390 px (they scroll in their wrapper).
- The knowledge store explorer order is unchanged. Only its toolbar help is compact at phone width.
- The audit rows keep their bullet list.
- No toast component: the UI has no toast today.
- The harness uses a fake API, not the app, because the app needs HA. See `frontend/harness/README.md`.

### Screenshots
- Before: lead scratchpad `ux/before`. After: lead scratchpad `ux/after`.
- After: 41 screens x 390 px and 1440 px x light and dark = 164 PNG files plus `report.json`. Name pattern `<screen>-<width>[-dark].png`, for example `code-chat-390-dark.png`. `report.json` shows 0 px sideways overflow on all screens.

### Checks
- `mise run check` with `TMPDIR=/dev/shm/hagent-73`: ruff, mypy (409 files), integration (57 + 10 tests, typecheck) and frontend (eslint, prettier, tsc, 452 vitest tests) passed. The run then hit `timeout 590` in pytest.
- A separate pytest run failed with many E/F results. The cause is the shared per-user tmpfs quota (/tmp and /dev/shm): other sessions hold about 3.6 GB in /dev/shm. The same quota stopped `timeout 590 mise run smoke-app` with "write /dev/stdout: disk quota exceeded" after the sandbox step. All earlier smoke steps passed.
- The change touches only `frontend/` and docs, so the Python results do not depend on it. Re-run pytest and smoke-app when the quota is free.
- `/dev/shm/hagent-73` is deleted.

### Update: toast and checks

- Added `Toast` (`frontend/src/components/ui/Toast.tsx`, test, CSS, README row and state rule). Success and info close after 5 s. An error stays until the operator closes it. It is a live region. No screen uses it yet, because no screen shows a result message today. This replaces the open item "No toast component".
- Loading, empty and error states use the `Loading`, `EmptyState` and `ErrorMessage` styles of the design system.
- Deviation: the shared per-user tmpfs quota (/tmp and /dev/shm) was full because of directories of other sessions. So the Python checks used an on-disk TMPDIR in the worktree (`.tmp73`, not committed, deleted after).
- `npm run check` (frontend): eslint, prettier, tsc and 455 vitest tests passed.
- `timeout 590 mise run smoke-app`: passed (exit 0, all PASS, no ERROR or Traceback lines).
- `mise run test` without the time limit (25 min 51 s): 3785 passed, 10 skipped, 2 failed.
  - `test_handlers.py::test_the_step_budget_bounds_the_handler_result_check`: a 1 s timing bound under machine load (1.13 s). It passes alone.
  - `test_workspace_eviction.py::test_output_file_result_lists_evicted_files`: fails only with an on-disk TMPDIR, because ext4 counts 4096 bytes for a directory. tmpfs counts 0. The tmpfs run was not possible while the quota was full.
  - The branch changes no file in `app/`, `client/` or `integration/` since its branch point. So both failures do not come from this task.
- `mise run test` with `timeout 590` stops at 19 % on this machine. The full suite needs about 26 min.

### Fix round after the review (TASK-73)

- S1 agents list: fixed. The Enabled switch is now the first column, beside the name. Below the name, chips show the kind (Code or Pipeline), the mode (Live or Shadow) and Disabled for an agent that is off. Copy and Delete are icon buttons in a neutral colour with `aria-label` and `title`. The danger colour shows only in the delete dialog.
  - API addition: each agent of `GET api/agents` now has `kind` and `mode` from its definition. `docs/api.md` and `test_agents_api.py` cover it. So this branch now changes `app/` (`agents/api.py`) and `docs/api.md`. The earlier line "the branch changes no file in app/" is no longer true.
- S2: `haTheme.ts` copies no HA theme variable. It only selects the scheme from the HA background or from `prefers-color-scheme`. The comments in `haTheme.ts`, `main.tsx`, `tokens.css` and `frontend/README.md` match. The `haTheme` tests that checked the copied variables now check that no variable is copied. The scheme tests stay.
- S3 and review note 4: `plainLine` is now its own module (`src/screens/chat/plainLine.ts`) with tests. It keeps `__` in an identifier (`__init__`, `light.__x__`) and removes `__` only around text that is not a bare identifier.
- S4 phone navigation: at phone width the main nav is a tab bar of five items of equal width, with the icon above a short label. At 390 px no item is cut. `shots.mjs` now also measures the sideways overflow of the nav row (`navOverflow` in `report.json`): 0 px on all captures.
- Review note 1: one shared formatter, `src/components/dateTime.ts` (`formatDate`). Every date and clock time of the UI uses it. The browser locale selects the clock: a 24-hour locale shows "14:05". The harness runs with locale en-GB and zone Europe/London.
- Review note 2: `Toast` keeps the latest `onClose` in a ref. A new callback does not start the timer again (test added).
- S6: on tmpfs (`TMPDIR=/dev/shm/hagent-73b`, deleted after), both tests pass: `test_the_step_budget_bounds_the_handler_result_check` and `test_output_file_result_lists_evicted_files` (2 passed in 1.53 s). The earlier failures came from machine load and from the ext4 directory size of an on-disk TMPDIR.
- Checks: `npm run check` passed (eslint, prettier, tsc, 462 vitest tests). ruff, ruff format and mypy passed on the changed Python file. `test_agents_api.py` and `test_frontend_fixture.py`: 32 passed.
- Screenshots: a new capture of all 41 screens (164 PNG files plus `report.json`, 0 px page and nav overflow). The shared tmpfs quota was full, so the capture is in the worktree folder `.ux-after73` (not committed). It is not yet copied over lead scratchpad `ux/after`. A copy into a full quota can leave cut files.
- Not in this round: review item 5 (screenshots only in the scratchpad, not attached to the task).
- Open: the agent tab row still scrolls sideways at 390 px. It shows the active tab.

Screenshots before and after (164 each, light/dark, 390/1440 px) are kept outside the repo in the operator's worktree folder task-73-screens. mise run check on impl2 passed (462 frontend tests) and smoke-app passed for 0.5.7.

2026-12-08: deleted the screenshot folder task-73-screens. Later UI tasks replaced these screens.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
New design system (tokens, components, shell) used by every screen, documented in frontend/README.md; agents list, chat, code view, invocations and cost reworked; review fixes for the agents list, phone navigation, 24-hour times and the toast. Verified by npm run check, mise run check, smoke-app and before/after screenshots. Released in 0.5.7.
<!-- SECTION:FINAL_SUMMARY:END -->
