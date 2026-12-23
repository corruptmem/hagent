---
id: TASK-221
title: Delete knowledge stores in bounded batches
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-09 09:58'
updated_date: '2026-12-18 22:26'
labels:
  - observing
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
- [x] #1 A store delete removes its passages, versions, sections and items in short batches, each one transaction, with a pause like the pipeline retention (pipeline/retention.py)
- [x] #2 The final delete of the store row does not scan search_passages (an index on store_id, or another way that EXPLAIN QUERY PLAN proves)
- [ ] #3 The size of the new index on the live search_passages table is measured before the migration is chosen
- [x] #4 A test proves that other database work waits at most one batch during the delete of a large store
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration (timestamp): knowledge_stores.deleted_at, and a partial index search_passages (store_id) WHERE store_id IS NOT NULL, so the final store delete does not scan search_passages (EXPLAIN QUERY PLAN test).
2. Store API delete and agent delete (private_store delete) mark the store: deleted_at, name 'deleted-<id>', private 0, no owner. Every store read skips a marked store.
3. knowledge/prune.py: a background component deletes passages, sections, items and versions of each marked store in short adaptive batches with pauses (Pace of pipeline/retention.py), then the store row. It wakes on knowledge and agents delete events, and resumes after start from deleted_at.
4. Tests: mark hides at once, prune finishes, lag and concurrent-query check, restart resumes, name reuse, search hides, EXPLAIN QUERY PLAN.
5. Measure the index size on a synthetic database; give the live query for AC #3.
6. Docs (design 13, api.md), changelog fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: migration 20261209131631_store_delete_prune (knowledge_stores.deleted_at; partial index search_passages_store_id ON search_passages (store_id) WHERE store_id IS NOT NULL). agents/store.py mark_store_deleted marks the store (deleted_at, name deleted-<id>, private 0, no owner); the store API delete and the agent delete use it. knowledge/prune.py StorePrune (owned by KnowledgeComponent) deletes passages, sections, items, versions, then the store row, in adaptive batches with the Pace of pipeline/retention.py and a pause of at least the batch time. It wakes on knowledge and agents deleted events and 30 s after start (resume). Readers skip a marked store: _STORE_SQL, search_stores, _check_stores.
Verified: EXPLAIN QUERY PLAN of DELETE FROM knowledge_stores WHERE id = ? shows SEARCH search_passages USING COVERING INDEX search_passages_store_id (test). Lag test: 1500 items x 4 versions; probe query waits at most one batch, loop lag < 0.5 s. Restart test resumes. 429 cross-cutting + 528 related tests pass.
AC #3 open: measured only on a synthetic database: 40.8 bytes per knowledge passage (20,000 knowledge + 400,000 history passages, 287 MB table: index 0.8 MB, build 96 ms warm). History passages have no store_id, so the partial index does not hold them. Live measure needed: SELECT COUNT(*) FROM search_passages WHERE store_id IS NOT NULL; and SELECT SUM(pgsize) FROM dbstat WHERE name = 'search_passages';

2026-12-09: merged into main (full check 5599 passed). AC #3 (live data) is checked after the next release.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-12-18 22:26
---
Archived on 2026-12-18 by TASK-255: hagent runs machine agents only. The operator removed the code harness, the pipeline harness and the knowledge stores.
---
<!-- COMMENTS:END -->
