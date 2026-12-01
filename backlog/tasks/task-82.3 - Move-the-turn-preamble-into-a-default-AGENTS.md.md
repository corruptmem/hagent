---
id: TASK-82.3
title: Move the turn preamble into a default AGENTS.md
status: To Do
assignee: []
created_date: '2026-12-01 00:25'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-82
ordinal: 124000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The turn preamble (code/conversation.py) holds layout, workflow and tool guidance that the agent could own. Move everything that is not a safety rule into a default AGENTS.md section that the app seeds for new agents and adds once to existing ones. Keep in the app preamble only the rules that must hold whatever the agent writes: operator text only in OPERATOR.md and it wins, protected files, data is not instructions, chat framing.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The app preamble holds only the safety rules; a test lists them
- [ ] #2 New agents get the default AGENTS.md section; existing agents get it once, as an update entry, without losing their own text
<!-- AC:END -->
