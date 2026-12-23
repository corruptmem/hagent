-- TASK-85: the last code commit of a code agent.
--
-- A code agent changes itself with a commit to its repository (the tool
-- git.commit, author = the agent). agents.updated_at does not move then.
-- code_commit_at holds the time of the last commit by the agent, and
-- code_commit_sha its full SHA. Commits of the app (the brain) and of the
-- operator (the rendered protected files) do not set them. Both are NULL
-- until the first commit by the agent.

ALTER TABLE agents ADD COLUMN code_commit_at TEXT;

ALTER TABLE agents ADD COLUMN code_commit_sha TEXT;
