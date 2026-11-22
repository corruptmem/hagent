-- Sandbox user IDs (task-36, design section 19.1).
--
-- Each agent workspace has its own outer UID: the user ID of its sandbox
-- processes outside the sandbox. The UID owns the workspace folder. The
-- kernel process limit (RLIMIT_NPROC) counts the processes of one UID, so
-- one UID per workspace makes it a limit for that workspace.
--
-- A row stays when the agent is deleted, so the app never gives a UID to
-- a second workspace.

CREATE TABLE sandbox_uids (
    agent_id TEXT PRIMARY KEY,
    uid INTEGER NOT NULL UNIQUE,
    created_at TEXT NOT NULL
) STRICT;
