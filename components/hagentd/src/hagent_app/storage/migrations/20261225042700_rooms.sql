-- TASK-268.2: rooms (design section 7.8, ADR "Let agents talk in rooms").
--
-- rooms holds one conversation of agents and people.
--   creator_kind  'agent' or 'person'. creator_id is NULL for a person when
--                 the login is off.
--   paused_at     set while a person paused the room
--   last_message  the number of the newest message. The numbers count inside
--                 one room, so they say nothing about other rooms.
--   last_join     the number of the newest member (room_members.joined)
--   changed_at    the last message or change
--
-- room_members holds the agents of a room. All people are in each room.
--   joined   the order of the joins
--   granted  1: a person added the agent. This permits it to talk with each
--            member that joined before it, without links.
--
-- room_messages holds the messages. sender_name stays when the agent goes.
--
-- room_mentions holds the agents that a message must wake. It is written in
-- the transaction of the message.
--   sender_id      the agent that sent the message, or NULL for a person
--   invocation_id  the invocation that wakes the agent. It has this ID before
--                  the router gets it, so a second submit makes no second one.
--   state          'pending': the router does not have it yet. 'sent': the
--                  router has it. 'refused': code says why.
-- A row of a sender that was not refused by a check counts for the hourly limit
-- of the pair (counted = 1).
--
-- room_withheld holds the messages that a member must not read, because it had
-- no permission to talk with the sender.
--
-- room_reads holds the newest message that a person read. user_id is '' when
-- the login is off.
--
-- Cost: six new tables. An older release ignores them.

CREATE TABLE rooms (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    creator_kind TEXT NOT NULL CHECK (creator_kind IN ('agent', 'person')),
    creator_id TEXT,
    creator_name TEXT,
    created_at TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    paused_at TEXT,
    last_message INTEGER NOT NULL DEFAULT 0,
    last_join INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE INDEX rooms_creator ON rooms (creator_id) WHERE creator_kind = 'agent';

CREATE TABLE room_members (
    room_id TEXT NOT NULL REFERENCES rooms (id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    joined INTEGER NOT NULL,
    granted INTEGER NOT NULL CHECK (granted IN (0, 1)),
    added_at TEXT NOT NULL,
    PRIMARY KEY (room_id, agent_id)
) STRICT;

CREATE INDEX room_members_agent ON room_members (agent_id);

CREATE TABLE room_messages (
    room_id TEXT NOT NULL REFERENCES rooms (id) ON DELETE CASCADE,
    id INTEGER NOT NULL,
    sender_kind TEXT NOT NULL CHECK (sender_kind IN ('agent', 'person')),
    sender_id TEXT,
    sender_name TEXT,
    at TEXT NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (room_id, id)
) STRICT;

CREATE INDEX room_messages_at ON room_messages (at);
CREATE INDEX room_messages_sender ON room_messages (sender_id, at)
    WHERE sender_kind = 'agent';

CREATE TABLE room_mentions (
    room_id TEXT NOT NULL,
    message_id INTEGER NOT NULL,
    agent_id TEXT NOT NULL,
    sender_id TEXT,
    at TEXT NOT NULL,
    invocation_id TEXT,
    state TEXT NOT NULL CHECK (state IN ('pending', 'sent', 'refused')),
    code TEXT,
    counted INTEGER NOT NULL CHECK (counted IN (0, 1)),
    PRIMARY KEY (room_id, message_id, agent_id),
    FOREIGN KEY (room_id, message_id)
        REFERENCES room_messages (room_id, id) ON DELETE CASCADE
) STRICT;

CREATE INDEX room_mentions_counted ON room_mentions (agent_id, at, sender_id)
    WHERE counted = 1;
CREATE INDEX room_mentions_pending ON room_mentions (at) WHERE state = 'pending';

CREATE TABLE room_withheld (
    room_id TEXT NOT NULL,
    message_id INTEGER NOT NULL,
    agent_id TEXT NOT NULL,
    PRIMARY KEY (room_id, message_id, agent_id),
    FOREIGN KEY (room_id, message_id)
        REFERENCES room_messages (room_id, id) ON DELETE CASCADE
) STRICT;

CREATE TABLE room_reads (
    room_id TEXT NOT NULL REFERENCES rooms (id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    message_id INTEGER NOT NULL,
    PRIMARY KEY (room_id, user_id)
) STRICT;
