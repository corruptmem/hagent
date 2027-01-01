-- Keep the panel and its receipts for exactly the lifetime of its post.
-- No old post has a panel. No backfill or table rebuild is necessary.
ALTER TABLE code_chat_posts ADD COLUMN panel TEXT;
CREATE TABLE panel_actions (
    post TEXT NOT NULL REFERENCES code_chat_posts(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    key TEXT NOT NULL,
    user_id TEXT,
    revision INTEGER NOT NULL,
    item_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(post,key)
) STRICT;
CREATE INDEX panel_action_rate ON panel_actions(agent_id,created_at);

DROP TRIGGER chat_size_edit;
CREATE TRIGGER chat_size_edit AFTER UPDATE OF text,panel ON code_chat_posts BEGIN
    INSERT INTO message_sizes(kind,agent_id,item,at,bytes)
    VALUES('chat',NEW.agent_id,NEW.id,NEW.created_at,
           MAX(1024,octet_length(NEW.text)) + COALESCE(octet_length(NEW.panel),0))
    ON CONFLICT(kind,item,number) DO UPDATE SET bytes=excluded.bytes;
END;
