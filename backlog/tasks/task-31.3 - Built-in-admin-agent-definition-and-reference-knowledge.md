---
id: TASK-31.3
title: Built-in admin agent definition and reference knowledge
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 21:24'
updated_date: '2026-11-22 01:13'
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
- [x] #1 A new installation creates the admin agent with a built-in default definition: the manage tools, knowledge and memory tools, no HA service access, chat as its only invocation source, and a default budget
- [x] #2 A read-only built-in knowledge store holds the reference text: the definition schema, the rule template language, the scope and approval model, history and epochs, and cost and caching; an app update replaces it with the text of the new version
- [x] #3 The person can edit the admin agent as any other agent; the agent list marks it as built-in
- [x] #4 The person can delete the admin agent and create it again from the default
- [x] #5 The admin agent is reachable from the chat screen and from an "Ask the admin agent" action on an agent, a rule and an invocation, which opens a chat with that item as context
- [x] #6 Tests cover creation on a new installation, the default definition, the reference store update and the context actions; tests do not call a provider API
- [x] #7 The built-in instructions tell the agent to help the person build and maintain agents and to explain its analysis; the built-in definition requires approval for every manage change tool and for no read tool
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation:
- Migration 0102: agents.builtin_key (unique among live agents; a deleted row keeps it) and knowledge_stores.builtin.
- builtin/admin.py: the default definition. tools.manage, knowledge and memory on; self off; HA level none (the manage.ha_catalog read tool gives the HA catalogue, so the agent needs no HA tool); review off; Assist off; budget.daily_usd null (follows the settings default agent budget, as the task-32 reset does); the reference store attached with read access. approval.tools is built from the registry: every manage tool with writes=True (the 13 change tools), no read tool. The task-26 prompt defaults apply (no own review prompt or summary text).
- builtin/component.py (BuiltinComponent, in default_components after knowledge): each start writes the reference store, creates the admin agent when no agent row with builtin_key admin exists (also on an existing installation), and stores the built-in definition of the installed version for a live admin agent (the reset target follows an app update; the live definition stays). A name conflict gets 'Admin agent 2' and so on. After a delete the next start does not create it again. POST api/agents/builtin/admin creates it again (409 builtin_exists when a live one exists). A failed sync or create is logged and does not stop the start.
- builtin/reference.py: the reference documents. Sections of docs/design.md by heading text (terms, ownership and definition incl. 7.3, tools/scopes/approval, invocation, rules, outputs, self-scheduling, knowledge/history/epochs/caching, review, cost controls), the Agent definition section of docs/api.md, docs/rule-templates.md, the definition JSON schema (from the model) and an index. KnowledgeService.sync_builtin_store saves them as documents with a fixed store ID, replaces only changed texts (no embedding cost on an unchanged start) and deletes documents that the package no longer has.
- Read-only: the knowledge service refuses every change of a built-in store (file write, upload, item delete, restore, store edit and delete) with 409 builtin_store; the manage plans of write_file and update_store refuse it before an approval; a definition can attach it with read access only (builtin_store_access).
- Packaging: hagent/Dockerfile and scripts/package-app.sh copy docs/; the app finds docs/ next to app/ as it finds frontend/dist. The smoke test now checks the reference documents and the admin agent.
- UI: built-in mark in the agent list, the agent header and the knowledge list; 'Create the admin agent' in the agent list when no live admin agent exists, else 'Ask the admin agent' (opens its chat); 'Ask the admin agent' on an agent (header), a rule and an invocation opens a new admin chat with about=<kind>:<ids>; the message box starts with the item kind and ID (and the agent name). The root route passes unknown search values through, so the chat page validates about again. New UI text is in help.ts (ADMIN). The built-in store screen shows a note.
- Docs: design section 7.3, api.md (builtin_key, the create route, builtin store, errors).

AC notes:
- AC #1: no automatic source starts the admin agent (self, review and Assist off). The definition has no per-agent source filter, so hagent.invoke and the AI Task entity can still call it; design 7.3 says so. Proposal: a source filter in the definition (not created).
- AC #5 reading: the action opens a new chat with the admin agent and prefills the first message with the item kind and ID; the person sends it, and the agent reads the item with the manage read tools. No server-side context object.

Evidence: app/tests/test_builtin.py (18 tests), frontend src/screens/AdminAgent.test.tsx (7 tests), adjusted tests for the extra agent (test_http_server, test_manage_changes, test_manage_tools). mise run check passes after git merge impl2 (1448 app tests, 193 frontend tests, integration tests). mise run smoke-app passes: 'PASS reference documents=14 admin agents=1'.

Proposals (no tasks created): (1) a per-agent invocation source filter; (2) hide the edit controls on the built-in store screen (they show and return 409 builtin_store); (3) design 7.3 can serve the design AC of task-31.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added the built-in admin agent and its reference store. Migration 0102 adds agents.builtin_key and knowledge_stores.builtin. On each start BuiltinComponent writes the read-only reference store (design and API sections, rule templates, definition JSON schema, from docs/ packaged into the image; only changed documents are rewritten) and creates the admin agent once (also on an existing installation; not again after a delete; POST api/agents/builtin/admin creates it again). The default definition has manage, knowledge and memory on, HA level none, self/review/Assist off, the settings default budget, and approval for every manage change tool and no read tool. The UI marks built-in items, offers 'Create the admin agent', and 'Ask the admin agent' on an agent, a rule and an invocation opens a prefilled admin chat. Verified with test_builtin.py (18), AdminAgent.test.tsx (7), mise run check after merging impl2 (1448 app, 193 frontend, integration) and mise run smoke-app. Left In Progress for the lead review.
<!-- SECTION:FINAL_SUMMARY:END -->
