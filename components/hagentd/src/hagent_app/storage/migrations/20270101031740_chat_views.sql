-- The MCP Apps view of a post (TASK-317). No old post has one.
ALTER TABLE code_chat_posts ADD COLUMN view TEXT;

DROP TRIGGER chat_size_edit;
CREATE TRIGGER chat_size_edit AFTER UPDATE OF text,panel,view ON code_chat_posts BEGIN
    INSERT INTO message_sizes(kind,agent_id,item,at,bytes)
    VALUES('chat',NEW.agent_id,NEW.id,NEW.created_at,
           MAX(1024,octet_length(NEW.text)) + COALESCE(octet_length(NEW.panel),0)
           + COALESCE(octet_length(NEW.view),0))
    ON CONFLICT(kind,item,number) DO UPDATE SET bytes=excluded.bytes;
END;
