-- Task-66.3: the Python environment of each code agent
-- (design-code-first section 8).
--
-- The operator owns env/pyproject.toml and env/uv.lock of a code agent.
-- This table holds the approved copy. The files in the working tree of the
-- agent are a rendering of it, and the app builds the environment only
-- from this copy. A new code agent gets a copy of the base template of the
-- app, once.
--
-- digest is the SHA-256 of the two files. built_digest and build name the
-- environment in force: the digest that it was built from and its folder
-- under <data folder>/envs/<agent ID>/. failed_digest, failed_at and error
-- record the last failed build. The old environment then stays in force.

CREATE TABLE code_envs (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id),
    pyproject BLOB NOT NULL,
    lock BLOB NOT NULL,
    digest TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    built_digest TEXT,
    build TEXT,
    built_at TEXT,
    failed_digest TEXT,
    failed_at TEXT,
    error TEXT
) STRICT;
