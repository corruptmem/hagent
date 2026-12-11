---
id: TASK-231.10
title: >-
  Machine agent screen: no tab strip; /versions and /report panels; no Agents
  menu on pages that are not agent pages
status: Done
assignee:
  - '@claude'
created_date: '2026-12-11 21:09'
updated_date: '2026-12-11 23:49'
labels:
  - frontend
  - machine
dependencies: []
parent_task_id: TASK-231
ordinal: 343000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decisions of 2026-12-11 after the design audit (part B). The machine agent screen drops the 'Chat · Code · Report' tab strip, as on the board MachineAgentChat. The Code tab content (chat model, versions with revert, export and delete) moves to a new /versions side panel; the Report tab content moves to a /report side panel; both open from the slash menu like the other panels. Pages that are not agent pages (Home, Health, New agent, Settings) show only the logo at the left of the top bar, with no 'Agents' menu, as on the boards Main, Health and NewAgent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The machine agent screen has no tab strip; /versions and /report open as side panels from the slash menu (test)
- [x] #2 Each action of the old Code and Report tabs works from the panels: revert, export, delete of a version, chat model (test)
- [x] #3 Pages that are not agent pages show no Agents menu in the top bar (test)
- [x] #4 Screenshots at 1440 and 390 px show no overflow
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add tabPanels to the harness UI registry; the machine harness maps code to versions and report to report.
2. Top bar: no Agents menu without an agent; no tab strip for a harness with tabPanels.
3. New machine panels /versions (chat model, versions) and /report (the Report content). Runs in the panel open the full trace route.
4. Router: /code and /report of such an agent open the chat with the panel; /report?trace= opens the trace route.
5. Fix stale links and texts; move the tests; README; change fragment; screenshots.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Build (commits 98cc78b9, ed063c29 on branch machine-panels):
- The harness registry has a new field tabPanels. The machine harness maps Code to /versions and Report to /report. The top bar shows no tab strip for such a harness. Code and pipeline agents keep their tabs.
- /versions shows the chat model and the versions with Revert, Export and Delete. The versions are rows now, not a table. On a narrow panel a row puts its actions below its text.
- /report shows the Report screen. A run opens the full trace page (FullTrace context in src/screens/inspect/fullTrace.ts).
- /agents/<id>/code, /report and /versions of a machine agent open the chat with the panel. /report?trace=<id> opens the trace page.
- Pages that are not agent pages show only the logo at the left of the top bar.
- MachineProblems no longer shows in /versions. The chat column already shows it. The next step text names /versions.
- At phone width, a short filter chip and a short segmented choice are 44 px wide. These two rules apply to the whole app. A run of all screens at 360 and 390 px shows no overflow.
- Tests: new machineTabPanels.test.tsx, the Code tab tests moved to machineVersions.test.tsx, a top bar test in Refined.test.tsx. npm run check: 85 files, 1018 tests pass.
- Screenshots: briefs/build-231.10-shots/.

2026-12-11 lead: merged into main (local, not pushed).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Machine agent screen has no tab strip; /versions and /report side panels carry the old Code and Report content; old URLs land on the panels; non-agent pages show only the logo. Checked on the VM at 1440 and 390 px. Released to the VM on 2026-12-11 (bbbf4e35, full check green: 7551 app tests, 1027 frontend, integration, machine agent).
<!-- SECTION:FINAL_SUMMARY:END -->
