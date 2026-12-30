-- The chat reads one pin per post, with the open pin first.
CREATE INDEX code_pins_message ON code_pins
    (agent_id, message_id, unpinned_at IS NOT NULL, pinned_at DESC);
CREATE INDEX code_pins_closed ON code_pins(agent_id, unpinned_at)
    WHERE unpinned_at IS NOT NULL;
