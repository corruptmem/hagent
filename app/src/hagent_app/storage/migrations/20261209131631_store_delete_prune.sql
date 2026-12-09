-- The delete of a knowledge store in batches (TASK-221,
-- knowledge/prune.py).
--
-- deleted_at marks a store that the user or an agent delete removed. The
-- app does not show a marked store, and no tool reads or writes it. The
-- background prune deletes its passages, document sections, items and
-- versions in short batches. Then it deletes the store row.
--
-- The foreign key search_passages.store_id has no index that starts with
-- store_id. Without one, the delete of a store row reads each row of
-- search_passages. The partial index search_passages_store_id holds only
-- the rows with a store_id: the passages of the knowledge collection. The
-- passages of the other collections (history, conversation, entity) have
-- no store_id, so the index stays small.
--
-- The migration adds a column with no value, and one index. CREATE INDEX
-- reads search_passages once. It rewrites no table.
--
-- The release before this migration does not read deleted_at. It shows a
-- marked store with the name 'deleted:<id>' until a later release prunes
-- it. So this migration needs no revert file.

ALTER TABLE knowledge_stores ADD COLUMN deleted_at TEXT;

CREATE INDEX search_passages_store_id ON search_passages (store_id)
    WHERE store_id IS NOT NULL;
