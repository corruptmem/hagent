-- TASK-245: the HA entities that an agent changed (outputs/changed.py).
--
-- The /outputs panel lists the change rows of one agent in a window: the
-- permitted calls of ha.call_service and ha.admin_change that are not
-- reads. The index tool_audit_agent (agent_id, created_at) also holds the
-- read rows. A machine agent and a code agent write one read row for each
-- HA read, so a scan through that index reads many rows that the list
-- does not use. This partial index holds only the change rows. A query
-- must name the same condition literally, so that SQLite uses the index.
--
-- Cost: SQLite reads tool_audit once to build the index. It writes one
-- index entry for each change row only, so the WAL grows by the size of
-- the index, not of the table. An older release ignores the index, so the
-- change needs no revert.

CREATE INDEX tool_audit_ha_change ON tool_audit (agent_id, created_at)
    WHERE tool IN ('ha.admin_change', 'ha.call_service')
        AND decision = 'allowed' AND level != 'read';
