---
id: TASK-231.5
title: 'Settings redesign: the pages for each agent type'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 02:51'
updated_date: '2026-12-10 05:38'
labels:
  - frontend
  - app
dependencies:
  - TASK-231.4
parent_task_id: TASK-231
ordinal: 318000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each agent type (Code, Pipeline, Machine) gets its own pages: Budget, Models, Skills (code), Knowledge, Prompts, Workspaces, Sandbox and Retention, as the type uses them. Models: allowed models are wildcard patterns (fnmatch for each entry), default '*'; an empty list migrates to ['*']; machine agents have no allowed-models setting. Job models are a read-first table (job and description, provider:model, effort, edit). Decision models are the built-ins plus extras, picked with chips. Knowledge stores belong to one agent type; the page shows three tiles (search mode, embedding model in use, texts waiting) and no intro line. No 'budget of calls of no agent'. No sandbox status line in Sandbox and no 'Not set / Write own text' line in Prompts. The design is the board 'Settings – Code, Pipeline and Machine pages' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Allowed models take wildcard patterns; an empty list migrates to ['*'] (test)
- [ ] #2 Job models show as a table and edit in place (test)
- [ ] #3 Each agent type shows only the pages that it uses; Machine shows Budget
- [ ] #4 Knowledge shows the three tiles for the stores of that agent type
<!-- AC:END -->
