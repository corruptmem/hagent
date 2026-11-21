---
id: TASK-28
title: Help text and clearer labels in the management UI
status: To Do
assignee: []
created_date: '2026-11-21 21:08'
labels:
  - frontend
dependencies:
  - TASK-25
references:
  - frontend/src/components/DefinitionForm.tsx
  - frontend/src/components/fields.tsx
  - frontend/src/components/KnowledgeEditor.tsx
  - frontend/src/screens
documentation:
  - docs/design.md
priority: medium
type: feature
ordinal: 28000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The management UI uses many terms from the design without explanation, for example "Inject main file", "Self tools", "Memory tools", "HA access level", "Read scope", "Control scope", "Concurrency", "Debounce", "Automatic recall", "Fallback", "Decision model", "Trial agreement" and "Path". Most form fields have no help text. A person who has not read the design cannot tell what a setting does or what to enter.

This task adds help text to every screen and every setting, and replaces labels that are jargon with plain labels. The task changes text and the components that show it. It does not change features or the management API.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Every field in the agent definition form, the knowledge store settings and the settings screen has a short help text that says what the setting does, what happens when it is on or off, and its default
- [ ] #2 Fields that take JSON, a cron expression, an entity list or a scope show an example of a valid value
- [ ] #3 Each screen and each tab has a one- or two-sentence introduction that says what the screen shows and what a person can do on it
- [ ] #4 Labels that are design jargon change to plain labels (for example "Inject main file" becomes "Include MAIN.md in every turn"); the definition field names in the API do not change
- [ ] #5 Table columns and status values with special meaning (for example path, outcome, fallback, scope decision, trial agreement) have an explanation that a person can open in place
- [ ] #6 The help text matches the behaviour in docs/design.md and docs/api.md; it uses ASD-STE100 style and contains no personal names, entity IDs or home details
- [ ] #7 All help text comes from one place in the frontend code, so that it is easy to review and change
- [ ] #8 Help text works with the keyboard and with a screen reader, and at phone width
- [ ] #9 A test fails if a field in the agent definition form or the settings screen has no help text
<!-- AC:END -->
