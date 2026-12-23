-- Task-51.5: sub-agents (ADR 2026-11-22).
--
-- A sub-agent is an agent that another agent (its parent) creates and
-- controls. agents.parent_agent_id names the parent. It is NULL for an
-- agent that the user or the app created. The core of a sub-agent stays
-- inside the core of each ancestor (subagents/bounds.py).
--
-- invocations.parent_invocation_id names the invocation of the parent that
-- sent the invocation of a sub-agent (a message tool or a sub-agent
-- handler). The trace and the cost of the parent read the sub-agent
-- invocations through it. It is NULL for every other invocation.

ALTER TABLE agents ADD COLUMN parent_agent_id TEXT REFERENCES agents (id);

CREATE INDEX agents_parent ON agents (parent_agent_id);

ALTER TABLE invocations ADD COLUMN parent_invocation_id TEXT;

CREATE INDEX invocations_parent ON invocations (parent_invocation_id)
    WHERE parent_invocation_id IS NOT NULL;
