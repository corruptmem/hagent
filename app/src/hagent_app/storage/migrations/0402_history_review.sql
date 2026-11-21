-- The pending review of an epoch (range 0400-0499, task-24).
--
-- A new epoch for a change of instructions asks for one review invocation
-- (design section 13.1). review holds the caller data of that review as
-- JSON until a review turn for the epoch finishes. Each turn of the agent
-- asks the router again while it is set, so a review that was cancelled,
-- refused or lost in a stop still runs. NULL: no review is pending.

ALTER TABLE history_epochs ADD COLUMN review TEXT;
