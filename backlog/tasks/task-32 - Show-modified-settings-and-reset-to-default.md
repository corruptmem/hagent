---
id: TASK-32
title: Show modified settings and reset to default
status: To Do
assignee: []
created_date: '2026-11-21 21:24'
labels:
  - frontend
  - app
dependencies: []
references:
  - frontend/src/screens/Settings.tsx
  - frontend/src/components/DefinitionForm.tsx
  - docs/api.md
priority: medium
type: feature
ordinal: 35000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A person cannot see which settings differ from their defaults, and cannot return a setting or an agent to its default in one action.

This task marks every setting that differs from its default, and adds reset actions: one setting, a section, all installation settings, and an agent definition back to its built-in default (for the admin agent) or to the defaults of a new agent (`GET api/agents/defaults`).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Every field on the settings screen and in the agent definition form shows a visual mark when its value differs from its default, and the help text shows the default value
- [ ] #2 Each marked field has a reset action that sets the default value; each section has a reset action for all its fields
- [ ] #3 The settings screen has a "Reset all settings" action; it does not delete API keys unless the person also selects that option
- [ ] #4 An agent has a "Reset to default" action: the admin agent returns to its built-in default definition; another agent returns to the defaults of a new agent but keeps its name, its private store and its rules unless the person selects otherwise
- [ ] #5 Every reset asks for confirmation, shows what will change, and creates a normal new version (agents) or settings change (installation), so that the person can undo it with a version restore
- [ ] #6 The management API returns the default of each installation setting and can reset one setting, many settings or an agent; docs/api.md describes it
- [ ] #7 The marks and reset actions work with the keyboard and at phone width
- [ ] #8 Tests cover the modified marks, each reset level, the API key option, the admin agent reset and the undo through a version restore; tests do not need a live HA
<!-- AC:END -->
