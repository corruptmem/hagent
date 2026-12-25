-- TASK-267.3: the unread messages of each machine chat.
--
-- machine_chat_order holds one row for each text message of an agent, and for
-- each card of a harness request, that is not a draft any more. seq only grows,
-- and AUTOINCREMENT never gives a number again. So a reader has one position in
-- the order in which the messages ended: the created_at of a draft is older than
-- its end. at is the time of the end.
--
-- machine_chat_reads: the last seq that a reader read in the chat of an agent.
-- machine_chat_readers: the last seq at the time when a reader first asked. The
-- older messages count as read.
--
-- reader is the ID of the HA user, or '' for all people while the login is off.

CREATE TABLE machine_chat_order (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL,
    message_id TEXT NOT NULL UNIQUE,
    at TEXT NOT NULL
) STRICT;

CREATE INDEX machine_chat_order_agent ON machine_chat_order (agent_id, seq);

CREATE TABLE machine_chat_reads (
    agent_id TEXT NOT NULL,
    reader TEXT NOT NULL,
    seq INTEGER NOT NULL,
    UNIQUE (agent_id, reader)
) STRICT;

CREATE TABLE machine_chat_readers (
    reader TEXT PRIMARY KEY,
    seq INTEGER NOT NULL
) STRICT;

INSERT INTO machine_chat_order (agent_id, message_id, at)
SELECT m.agent_id, m.id, m.created_at
FROM machine_messages m JOIN code_chat_posts p ON p.id = m.id
WHERE m.kind = 'text' AND m.state != 'draft' AND p.text != ''
ORDER BY m.created_at, m.rowid;

INSERT INTO machine_chat_readers (reader, seq)
SELECT '', COALESCE(MAX(seq), 0) FROM machine_chat_order;

-- The newest message of the operator in each chat.
CREATE INDEX machine_inbox_operator ON machine_inbox (agent_id, id)
    WHERE kind IN ('message', 'answer');
