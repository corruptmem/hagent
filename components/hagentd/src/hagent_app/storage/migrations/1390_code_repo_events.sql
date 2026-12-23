-- Task-66.2: events of the agent repositories of code agents
-- (design-code-first sections 5 and 7.2).
--
-- A code agent keeps its logic in a git repository under the data folder.
-- The app records here the events of the repository that the operator
-- must see. The first kind is protected_file_restored: a protected file
-- (core.toml, OPERATOR.md, env/pyproject.toml or env/uv.lock) differed
-- from the approved content, and the app wrote the approved content back.
--
-- path is the path of the file in the working tree. detail is a JSON
-- object, for example the reason ("changed", "missing", "symlink",
-- "hard_link", "not_a_file") and the SHA-256 of the approved content. It
-- never holds the content of the file in the tree, because that content
-- can come from a link to an app file.

CREATE TABLE code_repo_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    kind TEXT NOT NULL,
    path TEXT,
    detail TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX code_repo_events_agent ON code_repo_events (agent_id, id);
