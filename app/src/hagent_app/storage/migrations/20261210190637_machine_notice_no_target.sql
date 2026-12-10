-- TASK-210.34: the notice state 'no_target' of a machine message.
--
-- A message asks for a notice, but the setting pin_notify names no user and
-- no service. Before, the app stored 'sent' and sent nothing. The old rows
-- keep 'sent': no record says which targets the setting had then.
--
-- SQLite cannot change a CHECK constraint, so the table is built again with
-- the same columns in the same order, the same rows and rowids, and the same
-- indexes. No trigger and no other table refers to machine_messages. The
-- release before this one can read the new value, so the change needs no
-- revert.

CREATE TABLE machine_messages_new (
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
        'none', 'sent', 'limited', 'downgraded', 'no_target'
    )),
    expires_at TEXT,
    trace_id TEXT,
    span_id TEXT,
    attachments TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    request_id TEXT
) STRICT;

INSERT INTO machine_messages_new (rowid, id, agent_id, kind, state, title,
    in_reply_to, started_by, choices, question_state, answer, notify, notice,
    expires_at, trace_id, span_id, attachments, created_at, updated_at,
    request_id)
SELECT rowid, id, agent_id, kind, state, title, in_reply_to, started_by,
    choices, question_state, answer, notify, notice, expires_at, trace_id,
    span_id, attachments, created_at, updated_at, request_id
FROM machine_messages;

DROP TABLE machine_messages;

ALTER TABLE machine_messages_new RENAME TO machine_messages;

CREATE INDEX machine_messages_agent ON machine_messages (agent_id, created_at);
CREATE INDEX machine_messages_draft ON machine_messages (updated_at)
    WHERE state = 'draft';
CREATE INDEX machine_messages_question ON machine_messages (expires_at)
    WHERE question_state = 'open';
CREATE INDEX machine_messages_reply ON machine_messages (agent_id, in_reply_to)
    WHERE in_reply_to IS NOT NULL;
CREATE INDEX machine_messages_trace ON machine_messages (agent_id, trace_id)
    WHERE trace_id IS NOT NULL;
