-- TASK-266.1: named inboxes of machine agents (design-machine section 5.7.6).
--
-- machine_inbox:
--   inbox     the name of the inbox of the item. An inbox is only this name:
--             no table lists the inboxes. Each item before this migration goes
--             to 'default'.
--   item_key  the key of an item that the machine added, or NULL. It is unique
--             for each agent and inbox, in each state of the item. So a second
--             add with the same key makes no second item. The key goes with its
--             row (retention).
-- merge_key also holds the name of an 'event' item. A trigger merges only into
-- a trigger, and an event only into an event.
--
-- machine_inbox_drops:
--   inbox   the inbox that was full.
--   reason  NULL: the app dropped an item. Else the limit that refused an add
--           of the machine: 'inbox_full', 'events_full' or 'rate_limited'. The
--           machine got an error, so no item is lost. One row for each minute at
--           most.
--
-- The index machine_inbox_agent stays: the inbox list of the operator reads all
-- inboxes of an agent.

ALTER TABLE machine_inbox ADD COLUMN inbox TEXT NOT NULL DEFAULT 'default';
ALTER TABLE machine_inbox ADD COLUMN item_key TEXT;

CREATE INDEX machine_inbox_named ON machine_inbox (agent_id, inbox, state, id);
CREATE UNIQUE INDEX machine_inbox_key ON machine_inbox (agent_id, inbox, item_key)
    WHERE item_key IS NOT NULL;
CREATE INDEX machine_inbox_events ON machine_inbox (agent_id)
    WHERE kind = 'event' AND state IN ('queued', 'leased');

ALTER TABLE machine_inbox_drops ADD COLUMN inbox TEXT NOT NULL DEFAULT 'default';
ALTER TABLE machine_inbox_drops ADD COLUMN reason TEXT;
