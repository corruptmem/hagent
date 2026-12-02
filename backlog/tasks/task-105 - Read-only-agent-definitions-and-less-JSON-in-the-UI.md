---
id: TASK-105
title: Read-only agent definitions and less JSON in the UI
status: To Do
assignee: []
created_date: '2026-12-02 00:56'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 148000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator feedback 2026-12-02: changes to agents are made by the agents now, so the UI should show status, not edit forms. Remove the editing controls for schedules, permissions, subscriptions, models, budgets and other definition fields; keep editing only the operator instructions and the agent on/off switch. Remove long descriptive help paragraphs that nobody reads across the screens (keep short labels and tooltips). Hide raw JSON (definition specs, schemas, payloads) behind an explicit 'Show raw' toggle, default closed, with a readable rendering by default.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Definition screens are read-only views of status except operator instructions and on/off; removed forms leave no dead code or routes in the UI (API routes unchanged)
- [ ] #2 No descriptive paragraph longer than one short sentence remains on any screen; help moves to tooltips where still useful
- [ ] #3 Raw JSON appears only behind a 'Show raw' toggle, default closed, on every screen that showed it
- [ ] #4 Frontend tests updated; npm run check passes
<!-- AC:END -->
