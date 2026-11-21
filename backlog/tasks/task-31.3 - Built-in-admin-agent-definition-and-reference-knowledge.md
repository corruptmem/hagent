---
id: TASK-31.3
title: Built-in admin agent definition and reference knowledge
status: To Do
assignee: []
created_date: '2026-11-21 21:24'
updated_date: '2026-11-21 21:26'
labels:
  - app
  - frontend
dependencies:
  - TASK-32
parent_task_id: TASK-31
priority: medium
type: feature
ordinal: 34000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The installation ships with an admin agent that uses the `manage` tool group, with instructions and reference knowledge that teach it how hagent works.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A new installation creates the admin agent with a built-in default definition: the manage tools, knowledge and memory tools, no HA service access, chat as its only invocation source, and a default budget
- [ ] #2 A read-only built-in knowledge store holds the reference text: the definition schema, the rule template language, the scope and approval model, history and epochs, and cost and caching; an app update replaces it with the text of the new version
- [ ] #3 The person can edit the admin agent as any other agent; the agent list marks it as built-in
- [ ] #4 The person can delete the admin agent and create it again from the default
- [ ] #5 The admin agent is reachable from the chat screen and from an "Ask the admin agent" action on an agent, a rule and an invocation, which opens a chat with that item as context
- [ ] #6 Tests cover creation on a new installation, the default definition, the reference store update and the context actions; tests do not call a provider API
- [ ] #7 The built-in instructions tell the agent to help the person build and maintain agents and to explain its analysis; the built-in definition requires approval for every manage change tool and for no read tool
<!-- AC:END -->
