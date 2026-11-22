---
id: TASK-31.3
title: Built-in admin agent definition and reference knowledge
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 21:24'
updated_date: '2026-11-22 00:55'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 0102: agents.builtin_key (unique among live agents) and knowledge_stores.builtin.
2. Reference store (knowledge/reference.py): a fixed store ID, marked built-in. On each start the app builds the documents from the packaged docs (rule-templates.md, the definition section of api.md, design sections on scopes and approval, history and epochs, caching and cost) and the definition JSON schema. It replaces only changed documents and deletes documents that the package no longer has. The knowledge service refuses every person and agent change to a built-in store (builtin_store).
3. Admin agent (agents/builtin.py, BuiltinAgentsComponent): the default definition (manage on, knowledge and memory on, HA level none, self off, review off, Assist off, budget null = settings default, reference store read, approval.tools = every manage tool with writes=True). On start: create it once when no row with builtin_key admin exists (also on an existing installation); refresh the built-in definition of a live admin agent. Name conflict gets a suffix. POST api/agents/builtin/admin creates it again when no live admin agent exists. agent_json gets builtin_key.
4. Packaging: Dockerfile and package-app.sh copy docs/; the app finds docs at the repository root (as frontend/dist). mise run smoke-app.
5. Frontend: built-in mark and 'Create the admin agent' in the agent list; 'Ask the admin agent' on an agent, a rule and an invocation opens the admin chat with an about search parameter that prefills the message with the item; built-in mark on the reference store. Help text for new UI text.
6. Tests: creation on a new and an existing installation, no re-creation after delete, create again route, default definition (approval list drift), reset to the built-in default, reference store build/update/refusals, context actions (vitest).
7. Docs: design section on the admin agent, api.md (builtin_key, create route, builtin store). Merge impl2, mise run check, notes, report.
<!-- SECTION:PLAN:END -->
