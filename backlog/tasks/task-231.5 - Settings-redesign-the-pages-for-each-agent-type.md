---
id: TASK-231.5
title: 'Settings redesign: the pages for each agent type'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 02:51'
updated_date: '2026-12-10 06:10'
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
- [x] #1 Allowed models take wildcard patterns; an empty list migrates to ['*'] (test)
- [x] #2 Job models show as a table and edit in place (test)
- [x] #3 Each agent type shows only the pages that it uses; Machine shows Budget
- [x] #4 Knowledge shows the three tiles for the stores of that agent type
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. App: allowed_models takes each fnmatch pattern, also '*'. The API changes an empty list to ['*']. A timestamp migration changes each stored empty list. Tests.
2. Machine agents: the model relay and GET /self read allowed_models of the machine harness. Keep the setting and the Models page, as the brief says. Report the conflict with the task description.
3. App: GET api/knowledge/status takes 'kind' and counts the waiting texts of that agent type. The embedding model stays one value. Separate stores and models for each agent type change the architecture: propose a follow-up task with an ADR.
4. UI: rebuild each agent type page with SettingCard. Fields that save themselves get Save and Revert to default. Remove the old lines ('Default:', sandbox status, 'Not set').
5. UI: chips for allowed models and decision models, a read-first job table with edit in place, a Skills page for code agents with a slot for TASK-230, a Repository card on Workspaces, three Knowledge tiles.
6. Tests, docs/api.md, changes/TASK-231.5.md, screenshots at 1440 and 390 px, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built the pages of each agent type with the cards of TASK-231.4. Each field saves itself. Only the Skills card and the Knowledge card have one save.
Removed the old form parts (Field, PromptField, FormSection, DefaultsProvider). No screen used them.
Allowed models: the API and a migration change an empty list to ["*"].
Machine keeps the Models page. The relay checks allowed_models for each machine call, and GET /self lists models from it. Without the setting, machine agents could use each model.
Knowledge: GET api/knowledge/status takes kind. The waiting texts are those of one agent type. The app still has one embedding model for all agent types. A model for each type needs an ADR and its own task.
Skills: the finder of TASK-230 goes above the list. The page shows no search now.
Checks: ruff and strict mypy on the changed app files, 147 tests of the touched app files, npm run check (723 tests). Screenshots of each page at 1440 and 390 px: no overflow, no small touch target.
<!-- SECTION:NOTES:END -->
