-- Seek to a chat cursor even when many entries have the same time.
CREATE INDEX machine_posts_page ON machine_messages(agent_id, created_at, id);
CREATE INDEX machine_items_page ON machine_inbox(agent_id, created_at, id)
    WHERE kind IN ('message', 'answer');
-- One cursor for all record outputs, and one for the newest value of each key.
CREATE INDEX output_writes_agent ON output_writes(agent_id, id, key);
CREATE INDEX output_writes_latest ON output_writes(agent_id, key, id);
