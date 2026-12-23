-- The skill library (task-51.2, design section 13.7).
--
-- A skill is a named, versioned SKILL.md document with optional files. The
-- operator owns the shared library: owner_agent_id IS NULL. An agent owns
-- the skills that it writes: owner_agent_id is the agent. An agent and its
-- sub-agents see the skills of the agent.
--
-- source is where the skill came from:
--   operator  the operator wrote the text in the management UI or the API;
--   url       an import from a URL (a SKILL.md file or an archive);
--   git       an import from a Git repository (source_ref, source_path);
--   agent     an agent wrote it with skill.write.
-- source_pin is the commit SHA of a Git import, or the SHA-256 of a URL
-- import. A re-import compares it with the new content.
-- promoted_from is the agent that wrote a skill that the operator later
-- moved to the shared library. Agent rows stay after a delete (deleted_at),
-- so the skills of a deleted agent stay until the operator deletes them.

CREATE TABLE skills (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    owner_agent_id TEXT REFERENCES agents (id),
    source TEXT NOT NULL CHECK (source IN ('operator', 'url', 'git', 'agent')),
    source_url TEXT,
    source_ref TEXT,
    source_path TEXT,
    source_pin TEXT,
    promoted_from TEXT REFERENCES agents (id),
    current_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE UNIQUE INDEX skills_shared_name ON skills (name)
    WHERE owner_agent_id IS NULL;

CREATE UNIQUE INDEX skills_owner_name ON skills (owner_agent_id, name)
    WHERE owner_agent_id IS NOT NULL;

-- One row for each version. A version never changes. files is a JSON
-- object: relative path to text. author_agent_id is NULL for the operator.
CREATE TABLE skill_versions (
    skill_id TEXT NOT NULL REFERENCES skills (id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    description TEXT NOT NULL,
    text TEXT NOT NULL,
    files TEXT NOT NULL DEFAULT '{}',
    extra TEXT NOT NULL DEFAULT '{}',
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    author_agent_id TEXT REFERENCES agents (id),
    source_pin TEXT,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (skill_id, version)
) STRICT;
