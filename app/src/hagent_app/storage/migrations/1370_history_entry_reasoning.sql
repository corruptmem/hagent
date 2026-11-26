-- Task-60: carried reasoning.
--
-- A turn entry can hold the final model response of its turn, with the
-- encrypted reasoning of the provider (Pydantic AI message JSON with the
-- provider and the model). The prompt of a later turn of the same epoch
-- replays it after the entry, when the provider and the model are the same.
-- The column is NULL for every other entry, and for every entry that
-- existed before this migration. A new epoch never copies it.

ALTER TABLE history_entries ADD COLUMN reasoning TEXT;

-- An epoch with replays_off = 1 sends no replay. The runtime sets it when
-- the provider refuses a request with replays (a client error that is not
-- a rate limit or a key error). Later turns of the epoch then use the text
-- entries only, so the prompt changes once.
ALTER TABLE history_epochs ADD COLUMN replays_off INTEGER NOT NULL DEFAULT 0;
