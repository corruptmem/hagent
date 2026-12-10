-- TASK-210.16: messages and the inbox of machine agents (design-machine
-- sections 5.7 and 7.1). They replace the AG-UI chat of TASK-210.5.
--
-- machine_messages holds the machine fields of each agent message. The
-- text and the time stay in code_chat_posts (origin 'code', no turn), so
-- the pin store of code agents (pins/store.py) works on a machine message
-- unchanged. The CHECK of code_chat_posts.origin cannot change in place,
-- so a side table holds the other fields. id is the post ID without the
-- prefix 'post-'.
--   kind            'text' or 'step'.
--   state           'draft', 'final' or 'cut'.
--   started_by      an inbox item ID ('inbox-<n>') or 'agent'.
--   choices         JSON list of the choices of a question, or NULL.
--   question_state  NULL, or 'open', 'answered', 'expired', 'withdrawn'.
--   answer          JSON answer of a question, or NULL.
--   notice          what the app did with the notice: 'none', 'sent',
--                   'limited' or 'downgraded'.
--   attachments     JSON list of file IDs.
--
-- machine_inbox holds the inbox items. The ID grows for each new item of
-- the install (AUTOINCREMENT: retention deletes rows, and a reused ID would
-- look like an item that the agent has seen). merge_key names the trigger
-- of a trigger item: a new trigger merges into a queued item with the same
-- key. The lease is a row value, so it holds across an app restart.
--
-- machine_inbox_drops counts the trigger and peer items that the limit of
-- waiting items dropped. Retention keeps 24 hours of rows.
--
-- machine_options holds the message options of each agent (section 5.7.7).
--
-- machine_files holds the attachments (section 5.7.8). The content is in
-- the data folder (machine-files/<agent ID>/<file ID>). message_id is the
-- message that lists the file, or NULL before a message takes it.
--
-- The AG-UI run tables of TASK-210.5 go: no code reads them after this
-- task. Only test installs ran machine agents before it. The declared
-- ports of the removed mode 'agui' go too. The outer shell removes their
-- proxy devices at the next start of each machine.

CREATE TABLE machine_messages (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('text', 'step')),
    state TEXT NOT NULL CHECK (state IN ('draft', 'final', 'cut')),
    title TEXT,
    in_reply_to TEXT,
    started_by TEXT NOT NULL,
    choices TEXT,
    question_state TEXT CHECK (question_state IN (
        'open', 'answered', 'expired', 'withdrawn'
    )),
    answer TEXT,
    notify TEXT CHECK (notify IN ('normal', 'critical')),
    notice TEXT NOT NULL DEFAULT 'none' CHECK (notice IN (
        'none', 'sent', 'limited', 'downgraded'
    )),
    expires_at TEXT,
    trace_id TEXT,
    span_id TEXT,
    attachments TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE INDEX machine_messages_agent ON machine_messages (agent_id, created_at);
CREATE INDEX machine_messages_draft ON machine_messages (updated_at)
    WHERE state = 'draft';
CREATE INDEX machine_messages_question ON machine_messages (expires_at)
    WHERE question_state = 'open';

CREATE TABLE machine_inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    cause TEXT NOT NULL,
    cause_text TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN (
        'queued', 'leased', 'acked', 'expired', 'failed'
    )),
    attempt INTEGER NOT NULL DEFAULT 0,
    lease_until TEXT,
    deadline TEXT,
    invocation_id TEXT,
    trace_id TEXT NOT NULL,
    span_id TEXT NOT NULL,
    merge_key TEXT,
    data TEXT NOT NULL,
    result TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    ended_at TEXT
) STRICT;

CREATE INDEX machine_inbox_agent ON machine_inbox (agent_id, state, id);
CREATE INDEX machine_inbox_invocation ON machine_inbox (invocation_id);
CREATE INDEX machine_inbox_trace ON machine_inbox (agent_id, trace_id);
CREATE INDEX machine_inbox_ended ON machine_inbox (ended_at)
    WHERE ended_at IS NOT NULL;

CREATE TABLE machine_inbox_drops (
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    dropped_at TEXT NOT NULL
) STRICT;

CREATE INDEX machine_inbox_drops_agent ON machine_inbox_drops (agent_id, dropped_at);

CREATE TABLE machine_options (
    agent_id TEXT PRIMARY KEY,
    options TEXT NOT NULL,
    version INTEGER NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE machine_files (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('operator', 'agent')),
    name TEXT NOT NULL,
    size INTEGER NOT NULL,
    content_type TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    message_id TEXT,
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX machine_files_agent ON machine_files (agent_id, created_at);
CREATE INDEX machine_files_message ON machine_files (message_id);

DROP TABLE machine_run_events;
DROP TABLE machine_runs;

DELETE FROM machine_ports WHERE mode = 'agui';
