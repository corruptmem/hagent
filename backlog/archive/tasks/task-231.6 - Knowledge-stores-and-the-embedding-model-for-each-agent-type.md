---
id: TASK-231.6
title: Knowledge stores and the embedding model for each agent type
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 06:16'
updated_date: '2026-12-18 22:26'
labels:
  - app
  - knowledge
dependencies: []
documentation:
  - docs/decisions/2026-12-10-give-each-agent-type-its-own-knowledge-stores.md
parent_task_id: TASK-231
ordinal: 319000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided on 2026-12-09 that each agent type (harness) has its own knowledge stores and its own embedding model. Vectors of one type need no compatibility with another type. Today the app has one embedder and one embedding model, and a shared store can attach to agents of each type (found in TASK-231.5). Document embedding charges the budget of the agent type of the store, and the budget of calls of no agent (no_agent_daily_budget_usd) goes away. Machine agents have no stores. Write an ADR first.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An ADR records the decision and the migration of existing stores and vectors
- [ ] #2 Each store belongs to one agent type; an agent attaches only stores of its own type (test)
- [ ] #3 Each agent type that uses stores has its own embedding model setting; a change re-embeds only the stores of that type (test)
- [ ] #4 Embedding cost charges the budget of the agent type; no_agent_daily_budget_usd is removed with a migration of its stored value (test)
- [ ] #5 The Knowledge settings page of each type shows only that type's model and counts
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
ADR: docs/decisions/2026-12-10-give-each-agent-type-its-own-knowledge-stores.md. Do not start before the lead accepts the ADR and the open decisions in the report.

Each commit keeps the touched tests green. Run only the touched tests, through scripts/heavy.

1. Schema and migration.
   - New file storage/migrations/<timestamp>_knowledge_store_types.sql, its revert file, and a section in app/README.md.
   - knowledge_stores.agent_kind (nullable; the migration sets each row). The unique name index becomes (agent_kind, name).
   - provider_calls.harness and budget_reservations.harness (nullable, only for a call with no agent).
   - One backup table (tbl, row_key, old, new), as in code_job_models.
   - Steps: type of each store; copy of a store of two types (items, sections, versions, passages). The new store ID is lower(hex(randomblob(16))), because StoreId takes lower case only. A temporary table maps the old item IDs to the new ones for the sections. The copy of a private store: insert it with private = 0, clear private and owner_agent_id on the original, then set both on the copy; second reference store ID; new IDs in agent_versions, agents.builtin_definition, pipeline_versions.config and rule_versions of pipeline agents only (a text replacement of the ID; check the backtest tables too); machine attachments out; charge_agent_id NULL where the agent is of another type than the store; rows <kind>.embedding_model and <kind>.embedded_model in knowledge_settings from the old row, which stays; no_agent_daily_budget_usd to the backup.
   - Order of the revert: put the old IDs back and remove the second reference store; give duplicate names a suffix; drop the name index for each type; drop the new columns; create the global name index. A column with an index cannot go.
   - With no stored model row, write no new row: the option default applies to each type.
   - Tests (new test_migration_knowledge_store_types.py): each row of the ADR table; a disabled agent; a private store that a code agent attaches (the pipeline owner has the copy as its private store, and no code definition changes); two copied stores in one definition; equal counts of items, versions, sections and passages; no passage without a vector after the migration; full-text search finds the copy; the revert, also after edits, with name conflicts, and with another model (the older model row becomes null).

2. Feature and scope check.
   - harness/descriptor.py: Feature.KNOWLEDGE_STORES. harness/kinds.py: pipeline and code.
   - agents/store.py: the type rule, _check_stores (store_type, stores_not_supported), _store_name, create_agent (type of the private store).
   - knowledge/service.py: the type on StoreInfo, create, names, the built-in sync, and the rule in each method for an agent. tools/stores.py, knowledge/component.py (_ToolsStore), tools/store_tools.py, tools/workspace_tools.py, pipeline/rules and pipeline/turns/prompt.py: pass the type of the calling agent.
   - manage/reader.py, manage/writer.py, tools/manage.py, tools/manage_change.py: only stores of the type of the calling agent. Check again at apply, not only at plan.
   - builtin/reference.py, builtin/component.py: one reference store for each type.
   - Change of the type of a store with no live agent: one write transaction with the attachment check. It clears charge_agent_id of agents of the other type. With another model it needs the confirmed estimate (step 6).
   - Tests: for each definition path (create, edit, copy, restore, reset, sub-agent, manage, accepted [core], harness request, draft) a refused attachment. For each tool (knowledge.*, workspace.save_to_store, rule store file, manage.list_stores, list_items, read_item, read_text, search_knowledge, create_store, update_store, write_file) a spy store proves that an out-of-type call never reaches the store. A store with no type is refused.

3. Payer.
   - providers/meter.py: CallSpec.harness, payers, _totals, refusal text, no hold for a call with no agent; a call with no agent and no harness raises before the request. providers/embeddings.py: the argument. inspection/queries.py: the cost views.
   - Tests (test_providers_budget.py): the spend and the reservation count for the type; no hold; the refusal with no payer sends no request; a spent type does not stop the other type.

4. Embedder for each type.
   - knowledge/embedder.py: one embedder for each type with its own queue, query cache, error and retry. Chosen model and model in use. The prune deletes only a replaced model that no type uses, and texts with no passage.
   - knowledge/index.py: the search takes the type of the searched content. knowledge/entities.py and knowledge/history.py pass it. manage.search_history uses the type of the read agent and charges the calling agent.
   - The catalogue and the reference store only with a live agent of the type; wake the queue on an agents event.
   - The estimate: distinct texts with no vector, CHARS_PER_TOKEN, price table, split into the payer type and its agents.
   - Tests (test_knowledge_search.py and a new test_knowledge_types.py): a model change re-embeds only its type; search uses the old model until the end; change back costs nothing; off keeps vectors; two types with one model share vectors; the prune keeps the vectors of the other type; a missing key or a spent budget stops one type only; a start after the migration makes no embedding call.

5. Remove no_agent_daily_budget_usd.
   - settings/model.py (GENERAL_SETTINGS, OPERATOR_ONLY_SETTINGS, LEGACY_SETTINGS with an empty target, the patch model), settings/component.py, settings/api.py, providers/service.py, the meter (no_agent scope, budgets_today), tools/manage_change.py.
   - docs/link.md revision 15, docs/link-messages.json, the integration strings and runtime. Keep the removal of an old no_agent issue.
   - Tests: test_settings.py, test_harness_settings.py (an old history entry), test_link.py, the integration link tests.

6. API and docs.
   - Store object: agent_kind. GET stores?kind=. POST needs kind. PATCH takes kind for a store with no live agent.
   - GET and PUT api/knowledge/settings/{kind}; GET .../estimate. PUT gives 409 reindex_confirm_required with the estimate until confirm is true; 422 no_api_key and price_unknown. The old routes go.
   - GET api/knowledge/status needs kind. GET api/knowledge/search refuses stores of two types.
   - docs/api.md, docs/design.md (7.2, 13.3, 13.4, cost controls), docs/design-machine.md, app/README.md, changes/TASK-231.6.md.
   - Tests: test_knowledge_stores.py, test_knowledge_search.py, test_api_doc.

7. Frontend.
   - Knowledge settings page for each type: its own model, counts, estimate and confirmation. ResetAll: one option for each type. No budget of calls of no agent in types, fixtures and the agent list.
   - Knowledge screen: the type of each store, the type in the create form, the change of the type, the notice for a copied store. The attachment picker shows stores of the type of the agent only. A machine agent shows no stores.
   - Tests: Settings.test.tsx, SettingsReset.test.tsx, Knowledge.test.tsx, the definition view. Screenshots at 1440 and 390 px.

8. Before a deploy (lead): run the migration and the revert on a copy of the live database. Record the number of stores in each case, the copied stores, the time of the migration, and zero texts with no vector that had one before. Make a backup of the app first.

Order: 1 and 2 go into one merge, because the check needs the types. 3 goes before 4. 5 needs 3 and 4. The branch merges only as a whole: a release with a part of it would have calls with no budget.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10: wrote the ADR and the plan (no code). The lead reviews the ADR and the open decisions before the build.

2026-12-10 lead: accepts the ADR and the eight recommendations of the design. The build starts. The operator gets the decisions on copied stores, the missing separate limit and the manage group for a veto before a release.

2026-12-10: steps 1 and 2 are complete on the branch: the migration with its revert, and the rule that an agent reaches only the stores of its type. With 100,000 passages that each go into a copy, the migration took 7.9 s, the write-ahead log was 483 MiB for a database of 458 MiB, and the revert took 1.0 s.

Steps 3 to 5 are done (2026-12-10). A call of no agent pays from the budget of an agent type, and the setting no_agent_daily_budget_usd is gone. Each type has its own embedding model, queue and status. A change of the model needs a confirmed estimate. The settings routes of step 6 came with step 4. Open: the documents, the frontend, the merge of main and the last checks.

2026-12-10: steps 1 to 7 are complete on the branch knowledge-per-type, and main (with TASK-210.36) is merged into it. The Knowledge page of each agent type shows its own model and counts, and a change that costs money shows the estimate first. The store list and the store view show the agent type. The knowledge view of an agent lists the stores of its type only. The frontend check passed (751 tests), and the touched app and integration tests passed. One test did not pass: test_shellcheck_finds_nothing, because the development host has no shellcheck version. The sqlite3 program ran the revert file on a small test database. Open: the full check after the merge, and step 8 (the migration on a copy of the live database) before a deploy.

Fix round after the review (2026-12-11). Fixed S1 to S7, N2, N3 (document), N5 and N6. The changelog names N4 and N9. N1, N7 and N8 stay open for the lead.
- The migration and the revert also change the store IDs in invocation records and tool calls.
- A stored limit of 0 turns vector search off. The app logs the removed limit one time.
- One PATCH changes the type and the other fields of a store in one transaction.
- Measurement: 100,000 passages, 50,000 records, 100,000 tool calls, 867 MiB. Migration 13.6 s, WAL 876 MiB, revert 7.7 s.

Second fix round (2026-12-11). Fixed F1, F2, F3, F7, F9 and F10. F4 and F8 stay open for the lead. F5 and F6 are known limits in the ADR.
- Only a failed try that cost money makes the wait longer.
- The last query of the model in use decides the search mode in the status.
- The old vectors stay until each text has a vector of the new model. The estimate and the status name the agents with no budget.
- The first start applies the rule for 0 to the option installation_daily_budget_usd, but not in a new install.

2026-12-11 lead: two independent reviews and two fix rounds. Merged (9c52926f). Open: the full check, the VM, and step 8 (the migration and the revert on a copy of the live database) before the release for Home Assistant.

2026-12-11 lead: the first full check after the merge (9c52926f) had 1 failure: test_the_migration_adds_the_agents_deleted_before_it used the code of today on an old schema. The lead did not read the result, pushed, and released on the VM. Only the test was wrong; c16694a5 fixes it, and the full check of c16694a5 passed. The VM has 9c52926f: the app code is the same. The migration ran there in less than 0.1 s, with almost no knowledge data. Open: step 8, the trial on a copy of the live database (waits for the OK of the operator).
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-12-18 22:26
---
Archived on 2026-12-18 by TASK-255: hagent runs machine agents only. The operator removed the code harness, the pipeline harness and the knowledge stores.
---
<!-- COMMENTS:END -->
