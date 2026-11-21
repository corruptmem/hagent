-- The trace of a manual epoch (range 0400-0499, task-23).
--
-- history_epochs.trace_turn_id is the turn whose trace shows the start of
-- the epoch. A manual epoch (the "Compact now" action of the chat screen)
-- starts outside a turn. The first turn of that epoch then records the
-- epoch change and its summary in its trace, and sets this column. One
-- conditional UPDATE makes sure that only one turn records it.

ALTER TABLE history_epochs ADD COLUMN trace_turn_id TEXT;
