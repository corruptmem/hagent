---
id: TASK-221
title: Delete knowledge stores in bounded batches
status: To Do
assignee: []
created_date: '2026-12-09 09:58'
labels: []
dependencies: []
references:
  - TASK-219
  - TASK-98
priority: medium
ordinal: 283000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The delete of a knowledge store runs in one unbounded transaction on the database thread. Two paths do this: the delete of an agent with private_store "delete" (agents/store.py, _delete_one), and DELETE of a store through the store API (knowledge/service.py). The foreign keys cascade to knowledge_items, knowledge_document_sections, knowledge_item_versions and search_passages (with the FTS delete trigger for each row). knowledge_item_versions keeps each version with its content, and the store size_limit does not limit it. search_passages has no index that starts with store_id: the index search_passages_store is (collection, store_id, source_id). EXPLAIN QUERY PLAN of DELETE FROM knowledge_stores WHERE id = ? shows SCAN search_passages USING COVERING INDEX search_passages_store, so each store delete reads every passage of every agent. A background prune alone does not remove the scan, because the last delete of the store row still runs the foreign-key check. Found in the review of TASK-219. TASK-98 drops the old private stores with a migration and has the same cost.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A store delete removes its passages, versions, sections and items in short batches, each one transaction, with a pause like the pipeline retention (pipeline/retention.py)
- [ ] #2 The final delete of the store row does not scan search_passages (an index on store_id, or another way that EXPLAIN QUERY PLAN proves)
- [ ] #3 The size of the new index on the live search_passages table is measured before the migration is chosen
- [ ] #4 A test proves that other database work waits at most one batch during the delete of a large store
<!-- AC:END -->
