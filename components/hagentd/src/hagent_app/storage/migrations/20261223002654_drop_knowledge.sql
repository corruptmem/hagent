-- TASK-255.5: the app has no knowledge stores. This migration removes their
-- tables from the store.
--
-- The tables: the stores with their files, documents, sections and versions;
-- the settings of the embedding model of each agent type; and the search
-- index (the passages, the full-text index and the vectors). No code of this
-- release reads them.
--
-- No row of a machine agent is in these tables: a machine agent has no
-- knowledge stores (TASK-255). An agent keeps its notes in its machine. The
-- table knowledge_store_types_backup stays: the revert file of migration
-- 20261210211643 reads it.
--
-- The vectors are plain rows. No table uses the extension sqlite-vec, so a
-- database of an earlier version needs no extension for its upgrade.
--
-- The file keeps no copy of the dropped rows. Keep a copy of the database
-- when you need a stored file or document.
--
-- Cost: SQLite moves the pages of the dropped tables to the free list. The
-- file does not get smaller until a VACUUM.
--
-- The release before this migration needs the dropped tables: it does not
-- start without them. The file storage/revert/20261223002654_drop_knowledge.sql
-- builds them again, empty (app/README.md, "How to revert a migration").

DROP TRIGGER search_passages_ai;
DROP TRIGGER search_passages_ad;
DROP TRIGGER search_passages_au;
DROP TABLE search_fts;
DROP TABLE search_passages;
DROP TABLE search_embeddings;
DROP TABLE knowledge_settings;
DROP TABLE knowledge_document_sections;
DROP TABLE knowledge_item_versions;
DROP TABLE knowledge_items;
DROP TABLE knowledge_stores;
