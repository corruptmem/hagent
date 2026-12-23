-- TASK-109: the agent edits the [core] table of agent.toml and the
-- operator section of AGENTS.md itself, and a judge model checks each
-- change. The intake no longer reads requests/core.toml or
-- requests/OPERATOR.md. This migration closes each pending request of these
-- kinds as superseded, with a note for the agent.

UPDATE code_requests
SET status = 'superseded',
    note = 'The app no longer takes this kind of request (TASK-109). Edit '
        || 'the [core] table of agent.toml; a judge checks the change.',
    updated_at = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'),
    decided_at = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')
WHERE kind IN ('core', 'operator') AND status IN ('pending', 'applying');
