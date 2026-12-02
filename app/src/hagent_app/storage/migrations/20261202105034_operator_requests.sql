-- TASK-86: asynchronous operator requests. A code agent files an approval
-- request or a question, and goes on. The request waits in this table until
-- an approver decides it. It survives the end of the turn and a restart.
--
-- New columns of approval_requests:
--   mode          'wait': a call waits for the answer (the rule stage and
--                 other agents; the old rows). 'async': the request does
--                 not hold a call. The app delivers the decision later.
--   kind          'call': one held tool call. 'question': a question.
--   origin        'turn' (a code turn) or 'code' (the handler code), for an
--                 async row. The decision goes to the next turn or to a new
--                 invocation of the handler.
--   tool_call_id  the tool call ID of the model, or NULL.
--   dedupe_key    the hash of the agent, the tool and the checked request
--                 (or the question). One pending async row per key.
--   arguments     the arguments of a held call, as JSON. The app runs them
--                 again after an accept.
--   question      the question, as JSON, or NULL.
--   answer        the answer of a question, as JSON, or NULL.
--   result        the tool result of an accepted call, as JSON, or NULL.
--   run_at        when the app started the accepted call.
--   delivered_at  when the app delivered the decision to the agent.
--
-- New status 'answered' (a question got an answer) and new answer decision
-- 'answer'. SQLite cannot change a CHECK constraint, so this file builds
-- both tables again. The answers wait in a table with no foreign key while
-- the request table changes, so that no answer refers to a dropped table.

CREATE TABLE approval_requests_new (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    agent_version INTEGER NOT NULL,
    invocation_id TEXT,
    tool TEXT NOT NULL,
    summary TEXT NOT NULL,
    request TEXT NOT NULL,
    approvers TEXT NOT NULL,
    targets TEXT NOT NULL DEFAULT '[]',
    problems TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL CHECK (
        status IN (
            'pending', 'accepted', 'rejected', 'answered', 'timeout',
            'failed', 'cancelled', 'expired'
        )
    ),
    finished_at TEXT,
    answered_by TEXT,
    answered_via TEXT CHECK (answered_via IN ('notification', 'api')),
    reason TEXT,
    diff TEXT,
    mode TEXT NOT NULL DEFAULT 'wait' CHECK (mode IN ('wait', 'async')),
    kind TEXT NOT NULL DEFAULT 'call' CHECK (kind IN ('call', 'question')),
    origin TEXT CHECK (origin IN ('turn', 'code')),
    tool_call_id TEXT,
    dedupe_key TEXT,
    arguments TEXT,
    question TEXT,
    answer TEXT,
    result TEXT,
    run_at TEXT,
    delivered_at TEXT,
    -- A call that a shadow agent filed: its run after an accept is a
    -- shadow run too, also when the agent is live by then.
    shadow INTEGER NOT NULL DEFAULT 0 CHECK (shadow IN (0, 1)),
    FOREIGN KEY (agent_id, agent_version)
        REFERENCES agent_versions (agent_id, version)
) STRICT;

INSERT INTO approval_requests_new (
    id, created_at, expires_at, agent_id, agent_version, invocation_id, tool,
    summary, request, approvers, targets, problems, status, finished_at,
    answered_by, answered_via, reason, diff
)
SELECT
    id, created_at, expires_at, agent_id, agent_version, invocation_id, tool,
    summary, request, approvers, targets, problems, status, finished_at,
    answered_by, answered_via, reason, diff
FROM approval_requests;

CREATE TABLE approval_answers_copy AS SELECT * FROM approval_answers;

DROP TABLE approval_answers;
DROP TABLE approval_requests;
ALTER TABLE approval_requests_new RENAME TO approval_requests;

CREATE TABLE approval_answers (
    id INTEGER PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES approval_requests (id),
    received_at TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('accept', 'reject', 'answer')),
    user_id TEXT,
    via TEXT NOT NULL CHECK (via IN ('notification', 'api')),
    outcome TEXT NOT NULL CHECK (
        outcome IN ('applied', 'late', 'not_approver', 'no_user', 'app_user')
    )
) STRICT;

INSERT INTO approval_answers (
    id, request_id, received_at, decision, user_id, via, outcome
)
SELECT id, request_id, received_at, decision, user_id, via, outcome
FROM approval_answers_copy;

DROP TABLE approval_answers_copy;

CREATE INDEX approval_requests_status ON approval_requests (status, created_at);
CREATE INDEX approval_requests_agent ON approval_requests (agent_id, created_at);
CREATE UNIQUE INDEX approval_requests_open_key
    ON approval_requests (agent_id, dedupe_key)
    WHERE status = 'pending' AND dedupe_key IS NOT NULL;
CREATE INDEX approval_requests_undelivered
    ON approval_requests (created_at)
    WHERE mode = 'async' AND delivered_at IS NULL;
CREATE INDEX approval_answers_request ON approval_answers (request_id);
