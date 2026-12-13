-- TASK-241.7: the git repositories that a machine agent registers
-- (design-machine section 21).
--
-- machine_repos holds one row for each repository that the machine
-- registered through the channel path PUT /self/repos/{name}. path is the
-- absolute path of the folder in the machine that holds the .git folder.
-- The app reads the commits from it and keeps a mirror in its data folder.
-- The remote of each repository is in the agent definition
-- (machine.repos.<name>.remote): only a person sets it.
--
-- Cost: a new table, no row. An older release ignores it, so the change
-- needs no revert.

CREATE TABLE machine_repos (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, name)
) STRICT;
