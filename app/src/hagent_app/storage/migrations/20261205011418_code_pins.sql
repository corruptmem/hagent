-- TASK-158: pinned chat messages of code agents.
--
-- A code agent pins a chat message that needs a response from the
-- operator. The operator replies to the pinned message in the chat and
-- unpins it. Nothing waits: the agent goes on with its work.
--
-- code_chat_posts holds the chat messages that a code agent posted with
-- self.pin (text and title in one call). The final text of a turn is the
-- other kind of chat message of the agent; code_turns.reply holds it.
--   origin   'turn' (a conversation turn), 'code' (the handler code) or
--            'migration' (an open operator question of an earlier release).
--   turn_id  the conversation turn that posted it, or NULL.
--
-- code_pins holds one row for each pin. message_id names the pinned
-- message: 'post-<post ID>' or 'turn-<turn ID>' (the final text of an ok
-- turn). title is the short title of the agent (at most 120 characters).
-- unpinned_by is 'agent' or the HA user ID of the operator. A message has
-- at most one open pin.
--
-- code_pin_replies holds the replies of the operator. Each reply is also a
-- chat message (an invocation with the source 'chat').
--
-- The open operator questions (operator.ask, TASK-86) become pinned posts.
-- The question requests then end with the status 'cancelled' and a
-- delivered_at time, so that the delivery gives no decision to the agent.
-- The goal-stall question of the app (code/goal.py, STALL_QUESTION) stays
-- an open request. Its answer ends the escalation of the goal, and a chat
-- message does not. The filter uses the fixed start of its text.
-- The title is the question on one line: tabs and line breaks become
-- spaces, runs of spaces become one space, and the ends are trimmed. An
-- empty title becomes 'Question of the agent'.

CREATE TABLE code_chat_posts (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    turn_id INTEGER,
    invocation_id TEXT,
    origin TEXT NOT NULL CHECK (origin IN ('turn', 'code', 'migration')),
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX code_chat_posts_agent ON code_chat_posts (agent_id, created_at);
CREATE INDEX code_chat_posts_turn ON code_chat_posts (turn_id);

CREATE TABLE code_pins (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    title TEXT NOT NULL,
    pinned_at TEXT NOT NULL,
    unpinned_at TEXT,
    unpinned_by TEXT
) STRICT;

CREATE UNIQUE INDEX code_pins_open
    ON code_pins (agent_id, message_id) WHERE unpinned_at IS NULL;
CREATE INDEX code_pins_agent ON code_pins (agent_id, pinned_at);

CREATE TABLE code_pin_replies (
    id INTEGER PRIMARY KEY,
    pin_id TEXT NOT NULL REFERENCES code_pins (id),
    invocation_id TEXT NOT NULL,
    user_id TEXT,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX code_pin_replies_pin ON code_pin_replies (pin_id, id);

-- The migration of the open questions. The new IDs come from the request
-- IDs, so the three statements agree without a temporary table.
INSERT INTO code_chat_posts (id, agent_id, turn_id, invocation_id, origin, text,
                             created_at)
SELECT
    r.id,
    r.agent_id,
    NULL,
    r.invocation_id,
    'migration',
    json_extract(r.question, '$.question') || coalesce(
        (
            SELECT char(10) || char(10) || 'Options: ' || group_concat(
                json_extract(o.value, '$.label'), ', '
            )
            FROM json_each(r.question, '$.options') AS o
        ),
        ''
    ),
    r.created_at
FROM approval_requests AS r
WHERE r.mode = 'async' AND r.kind = 'question' AND r.status = 'pending'
    AND json_extract(r.question, '$.question') IS NOT NULL
    AND json_extract(r.question, '$.question') NOT LIKE 'The agent paused its goal: %';

INSERT INTO code_pins (id, agent_id, message_id, title, pinned_at)
SELECT
    p.id,
    p.agent_id,
    'post-' || p.id,
    coalesce(
        nullif(
            trim(substr(
                trim(replace(replace(replace(replace(replace(replace(replace(
                    json_extract(r.question, '$.question'),
                    char(9), ' '), char(10), ' '), char(13), ' '),
                    '        ', ' '), '    ', ' '), '  ', ' '), '  ', ' ')),
                1, 120
            )),
            ''
        ),
        'Question of the agent'
    ),
    p.created_at
FROM code_chat_posts AS p
JOIN approval_requests AS r ON r.id = p.id
WHERE p.origin = 'migration';

UPDATE approval_requests
SET status = 'cancelled',
    finished_at = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'),
    delivered_at = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'),
    reason = 'moved to a pinned chat message (TASK-158)'
WHERE mode = 'async' AND kind = 'question' AND status = 'pending'
    AND id IN (SELECT id FROM code_chat_posts WHERE origin = 'migration');

-- The setting pin_notify names the targets of the notice of a new pin. Its
-- first value is the phone approvers of the stored approval settings, so
-- that the same people get the notice. An approver with an explicit notify
-- service list gives these services instead of the user. The API-only
-- approvers get no notice, as before.
INSERT INTO app_settings (key, value, updated_at)
SELECT
    'pin_notify',
    json_object(
        'users', (
            SELECT json_group_array(a.value)
            FROM json_each(s.value, '$.approvers') AS a
            WHERE json_type(s.value, '$.notify_services."' || a.value || '"') IS NULL
        ),
        'services', (
            SELECT json_group_array(DISTINCT svc.value)
            FROM json_each(s.value, '$.notify_services') AS lists,
                json_each(lists.value) AS svc
        )
    ),
    strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')
FROM app_settings AS s
WHERE s.key = 'approvals'
    AND NOT EXISTS (SELECT 1 FROM app_settings WHERE key = 'pin_notify');
