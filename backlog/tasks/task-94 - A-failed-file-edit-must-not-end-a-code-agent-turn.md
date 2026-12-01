---
id: TASK-94
title: A failed file edit must not end a code agent turn
status: To Do
assignee: []
created_date: '2026-12-01 20:00'
labels: []
dependencies: []
priority: high
type: bug
ordinal: 137000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Code conversation agents use retries={"tools": 1} (app/src/hagent_app/code/conversation.py, ModelAgent construction). When a tool such as edit_file raises ModelRetry twice in a row (for example old text not found), Pydantic AI raises UnexpectedModelBehavior: 'Tool edit_file exceeded max retries count of 1' and the whole turn fails. A live code agent lost two hourly turns of 6-7 minutes each this way. A model error on a file tool is normal and must go back to the model as a tool error, not end the turn.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Code conversation agents allow a tool retry count that lets a model correct normal tool mistakes (more than 1; state the chosen value and why)
- [ ] #2 A test shows two or more consecutive edit_file failures followed by a correct edit finish the turn OK
- [ ] #3 Sub-agents and goal turns use the same rule
- [ ] #4 A runaway retry loop stays bounded (loop detection or a cap) and a test shows it
<!-- AC:END -->
