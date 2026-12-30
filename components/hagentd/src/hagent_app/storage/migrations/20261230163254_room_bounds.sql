CREATE INDEX rooms_page ON rooms(changed_at DESC, id);
INSERT INTO message_backfill SELECT 'room', MAX(rowid) FROM room_messages
    HAVING MAX(rowid) IS NOT NULL;

CREATE TRIGGER room_size_add AFTER INSERT ON room_messages BEGIN
    INSERT INTO message_sizes(kind,agent_id,item,number,at,bytes)
    SELECT 'room',creator_id,NEW.room_id,NEW.id,NEW.at,MAX(1024,octet_length(NEW.text))
    FROM rooms WHERE id=NEW.room_id AND creator_kind='agent';
END;
CREATE TRIGGER room_size_remove AFTER DELETE ON room_messages BEGIN
    DELETE FROM message_sizes WHERE kind='room' AND item=OLD.room_id AND number=OLD.id;
END;

-- An early removal must not give a sender extra posts or mentions.
CREATE TABLE room_rate_history(sender TEXT NOT NULL, recipient TEXT, at TEXT NOT NULL) STRICT;
CREATE INDEX room_rate_sender ON room_rate_history(sender,recipient,at);
CREATE INDEX room_rate_age ON room_rate_history(at);
CREATE TRIGGER room_keep_rate BEFORE DELETE ON room_messages
WHEN OLD.sender_kind='agent' AND julianday(OLD.at) >= julianday('now','-1 hour') BEGIN
    INSERT INTO room_rate_history VALUES (OLD.sender_id,NULL,OLD.at);
    INSERT INTO room_rate_history SELECT sender_id,agent_id,at FROM room_mentions
        WHERE room_id=OLD.room_id AND message_id=OLD.id AND counted=1;
END;
