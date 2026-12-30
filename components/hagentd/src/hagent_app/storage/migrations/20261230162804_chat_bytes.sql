-- Keep the size and order apart from large texts. Old rows enter the
-- index in batches on the database worker, outside the migration.
CREATE TABLE message_sizes (
    kind TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    item TEXT NOT NULL,
    number INTEGER NOT NULL DEFAULT 0,
    at TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    PRIMARY KEY(kind, item, number)
) STRICT;
CREATE INDEX message_oldest ON message_sizes (kind, agent_id, at);
CREATE TABLE message_usage (
    kind TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    PRIMARY KEY(kind, agent_id)
) STRICT;
CREATE TABLE message_backfill (kind TEXT PRIMARY KEY, cursor INTEGER NOT NULL) STRICT;
INSERT INTO message_backfill SELECT 'chat', MAX(rowid) FROM code_chat_posts
    HAVING MAX(rowid) IS NOT NULL;

CREATE TRIGGER size_add AFTER INSERT ON message_sizes BEGIN
    INSERT INTO message_usage VALUES(NEW.kind, NEW.agent_id, NEW.bytes)
    ON CONFLICT(kind, agent_id) DO UPDATE SET bytes = bytes + NEW.bytes;
END;
CREATE TRIGGER size_edit AFTER UPDATE OF bytes ON message_sizes BEGIN
    UPDATE message_usage SET bytes = bytes + NEW.bytes - OLD.bytes
    WHERE kind = NEW.kind AND agent_id = NEW.agent_id;
END;
CREATE TRIGGER size_remove AFTER DELETE ON message_sizes BEGIN
    UPDATE message_usage SET bytes = bytes - OLD.bytes
    WHERE kind = OLD.kind AND agent_id = OLD.agent_id;
    DELETE FROM message_usage WHERE kind = OLD.kind AND agent_id = OLD.agent_id AND bytes = 0;
END;

CREATE TRIGGER chat_size_add AFTER INSERT ON code_chat_posts BEGIN
    INSERT INTO message_sizes(kind,agent_id,item,at,bytes)
    VALUES('chat',NEW.agent_id,NEW.id,NEW.created_at,MAX(1024,octet_length(NEW.text)));
END;
CREATE TRIGGER chat_size_edit AFTER UPDATE OF text ON code_chat_posts BEGIN
    INSERT INTO message_sizes(kind,agent_id,item,at,bytes)
    VALUES('chat',NEW.agent_id,NEW.id,NEW.created_at,MAX(1024,octet_length(NEW.text)))
    ON CONFLICT(kind,item,number) DO UPDATE SET bytes=excluded.bytes;
END;
CREATE TRIGGER chat_size_remove AFTER DELETE ON code_chat_posts BEGIN
    DELETE FROM message_sizes WHERE kind='chat' AND item=OLD.id AND number=0;
END;
