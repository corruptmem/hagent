-- TASK-210.30: the template repository of a machine agent
-- (design-machine section 19).
--
-- machine_templates holds the template that a machine agent starts from:
--   url        the repository URL, with no secret in it
--   ref        the branch or tag that the page showed; ref_kind tells which
--   commit_id  the pinned commit: the machine gets exactly this tree
--   base       the base of the manifest
--   setup      the path of the setup script, or NULL
--   entry      the path of the agent entry, or NULL (the default agent runs)
--   ports      the ports of the manifest as JSON (information only)
--   state      staged: the tar file waits in the data directory;
--              applied: the files are in the machine
--   error      the last error of the step that puts the files in the machine
--
-- machine_template_keys holds the deploy key of a private template. It is a
-- secret: the API never returns it, the backup export leaves the table empty,
-- and the row goes with the agent.
--
-- Cost: two new tables. No row of another table changes.

CREATE TABLE machine_templates (
    agent_id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    ref TEXT NOT NULL,
    ref_kind TEXT NOT NULL,
    commit_id TEXT NOT NULL,
    base TEXT NOT NULL,
    setup TEXT,
    entry TEXT,
    ports TEXT NOT NULL,
    files INTEGER NOT NULL,
    bytes INTEGER NOT NULL,
    state TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL,
    applied_at TEXT
) STRICT;

CREATE TABLE machine_template_keys (
    agent_id TEXT PRIMARY KEY,
    key TEXT NOT NULL
) STRICT;
