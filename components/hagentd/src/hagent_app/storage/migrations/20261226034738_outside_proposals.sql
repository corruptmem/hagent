-- TASK-274.4: the changes that connected programs propose with git.
--
-- One row is one proposal: a branch that a program pushed for a repository of
-- an agent. ``access_id`` names the access that pushed it. It is no foreign key,
-- because a proposal outlives its access. So the row keeps the names of the program
-- and of the person. ``commit_id`` is the newest commit of the branch and
-- ``base_id`` the newest commit that it shares with ``main``. ``title`` is the
-- first line of the commit message: data of the program.
--
-- ``state`` is ``open``, ``merged`` (``main`` has the commit), ``declined`` (the
-- agent refused it, with ``note``) or ``withdrawn``. The times are seconds since
-- 1970 (UTC).
--
-- ``notice_id`` is the ID of the invocation that tells the agent of ``commit_id``.
-- The app stores it before it sends the message, and sets ``notified`` when the
-- message is in the inbox. So a restart loses no message and sends none twice, also
-- when the retention deleted the invocation.

CREATE TABLE outside_proposals (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    repository TEXT NOT NULL,
    access_id TEXT NOT NULL,
    branch TEXT NOT NULL,
    commit_id TEXT NOT NULL,
    base_id TEXT NOT NULL,
    title TEXT NOT NULL,
    program TEXT NOT NULL,
    user_id TEXT NOT NULL,
    user_name TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'open'
        CHECK (state IN ('open', 'merged', 'declined', 'withdrawn')),
    note TEXT,
    notice_id TEXT NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0 CHECK (notified IN (0, 1)),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    ended_at REAL
) STRICT;

CREATE UNIQUE INDEX outside_proposals_open
    ON outside_proposals (access_id, agent_id, repository, branch)
    WHERE state = 'open';
CREATE INDEX outside_proposals_agent
    ON outside_proposals (agent_id, repository, state);
CREATE INDEX outside_proposals_access ON outside_proposals (access_id);
