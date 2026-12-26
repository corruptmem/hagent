-- TASK-276.1: agents hear each room message (design section 7.8, ADR
-- "Let agents hear each room message").
--
-- rooms:
--   quiet_after  the number of the message that made the room quiet: from then
--                on, only agents talked. NULL: the room is not quiet. Only a
--                message of a person sets it to NULL.
--
-- room_members:
--   hears      'all': the agent hears each message. 'mentions': a person set it
--              to mentions only.
--   heard      the cursor: the number of the last message that the app handed
--              over or left out. The app writes it in the transaction of the
--              inbox item. A member of now starts at the newest message. NULL
--              means the same: an older release makes such a member.
--   read_item  the newest inbox item of the room that the agent had when it
--              last read the messages (the activity "reading").
--
-- room_hearing holds the word of the program of each agent: hears = 1 means that
-- it knows the inbox items 'room_news'. No row: it never said so.
-- unconfirmed = 1: the program knew them, then the app began a start of the machine,
-- and this start did not succeed yet. New messages then want a start.
--
-- room_wakes holds the agents whose news wants a start of the machine. A start
-- of the machine deletes the row. tries is the number of tries, tried_at the time
-- of the last one, and next_at the time of the next one.
--
-- room_reactions holds the emojis on the messages. sender_id is '' for a person
-- when the login is off. The order of the rows is the order of the reactions.
--
-- machine_inbox_rooms finds the waiting items of the rooms.
--
-- Cost: an older release ignores the columns and the tables. It gives an agent a
-- waiting 'room_news' item. The program of the agent can be one that does not know
-- this kind: also in this release, an item that the agent had comes back after a
-- restart of the machine, when its lease ends. An older release also does not end
-- the quiet state and does not move the cursor. The next start of this release
-- repairs both (rooms/news.py, "repair").

ALTER TABLE rooms ADD COLUMN quiet_after INTEGER;

ALTER TABLE room_members ADD COLUMN hears TEXT NOT NULL DEFAULT 'all'
    CHECK (hears IN ('all', 'mentions'));
ALTER TABLE room_members ADD COLUMN heard INTEGER;
ALTER TABLE room_members ADD COLUMN read_item INTEGER NOT NULL DEFAULT 0;
UPDATE room_members SET heard =
    (SELECT last_message FROM rooms WHERE id = room_members.room_id);

CREATE TABLE room_hearing (
    agent_id TEXT PRIMARY KEY,
    hears INTEGER NOT NULL CHECK (hears IN (0, 1)),
    unconfirmed INTEGER NOT NULL DEFAULT 0 CHECK (unconfirmed IN (0, 1))
) STRICT;

CREATE TABLE room_wakes (
    agent_id TEXT PRIMARY KEY,
    tries INTEGER NOT NULL,
    tried_at TEXT,
    next_at TEXT NOT NULL
) STRICT;

CREATE TABLE room_reactions (
    id INTEGER PRIMARY KEY,
    room_id TEXT NOT NULL,
    message_id INTEGER NOT NULL,
    emoji TEXT NOT NULL,
    sender_kind TEXT NOT NULL CHECK (sender_kind IN ('agent', 'person')),
    sender_id TEXT NOT NULL,
    sender_name TEXT,
    at TEXT NOT NULL,
    UNIQUE (room_id, message_id, emoji, sender_kind, sender_id),
    FOREIGN KEY (room_id, message_id)
        REFERENCES room_messages (room_id, id) ON DELETE CASCADE
) STRICT;

CREATE INDEX machine_inbox_rooms ON machine_inbox (agent_id)
    WHERE kind IN ('room', 'room_news') AND state IN ('queued', 'leased');
