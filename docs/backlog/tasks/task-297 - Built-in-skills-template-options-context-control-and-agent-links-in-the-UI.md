---
id: TASK-297
title: 'Built-in skills, template options, context control and agent links in the UI'
status: Done
assignee: []
created_date: '2026-12-31 03:11'
updated_date: '2026-12-31 07:21'
labels: []
dependencies: []
priority: high
type: feature
ordinal: 548000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator asked on 2026-12-31 for four parts. (1) Skills that come with the default agent. (2) A manifest of a machine image: its skills and settings show on the New agent page and can be switched on, off or set. (3) The default agent sees a meter in each model call and can edit its own context while it runs. (4) An agent can put links in the header of its page and controls in the message box, for example the chat model. Nothing goes live or is published without a new approval.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each subtask is done or cancelled with a reason
- [x] #2 The playground shows all four parts together with the default agent
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
All five parts are on main. A walk through the pages of a playground with two real models, at computer and phone width, proved the four parts together. It found eight faults, and all are fixed (82e1cf03): for example a skill that was off was still used, and prices in the meter and the model menu were two times too high. Not live yet: it needs a new agent image and an update of the server.
<!-- SECTION:FINAL_SUMMARY:END -->
