-- TASK-109: the record of each change to a guarded path of a code agent.
--
-- A tool call judge, or the diff check after a command, at a commit and at
-- a reload point, sends each change of a guarded path (agent.toml,
-- AGENTS.md, env/, .agents/skills/ and .hagent/goal.json by default) to a
-- judge model. The app records each change with the verdict. A rejected
-- change goes back to the accepted bytes.
--
-- source: tool (a judged file tool call), command, commit, turn_start,
-- reload. verdict: accepted or rejected. flags is a JSON array: reach,
-- core, operator_section, judge, goal. answers is a JSON array of
-- {question, answer}. diff is the unified diff that the judge saw, cut at
-- 40,000 characters. It never holds the bytes of a file that the read
-- rules refused (a link to an app file). applied says what the app did
-- with an accepted change, for example the new definition version.

CREATE TABLE code_guarded_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    path TEXT NOT NULL,
    source TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('accepted', 'rejected')),
    flags TEXT NOT NULL DEFAULT '[]',
    reason TEXT NOT NULL DEFAULT '',
    answers TEXT NOT NULL DEFAULT '[]',
    diff TEXT NOT NULL DEFAULT '',
    applied TEXT NOT NULL DEFAULT '',
    turn_id INTEGER,
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX code_guarded_changes_agent ON code_guarded_changes (agent_id, id);
