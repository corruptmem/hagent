-- Task-60: carried reasoning.
--
-- A turn entry can hold the final model response of its turn, with the
-- encrypted reasoning of the provider (Pydantic AI message JSON with the
-- provider and the model). The prompt of a later turn of the same epoch
-- replays it after the entry, when the provider and the model are the same.
-- The column is NULL for every other entry, and for every entry that
-- existed before this migration. A new epoch never copies it.

ALTER TABLE history_entries ADD COLUMN reasoning TEXT;
