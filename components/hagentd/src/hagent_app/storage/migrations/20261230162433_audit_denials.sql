-- One counter per agent and UTC day. Avoid an index build over old requests.
CREATE TABLE audit_denials (
    agent_id TEXT NOT NULL,
    day TEXT NOT NULL,
    calls INTEGER NOT NULL,
    summary INTEGER,
    PRIMARY KEY(agent_id, day)
) STRICT;

-- Keep audit IDs unique even when retention removes the newest row.
CREATE TABLE audit_sequence (last_id INTEGER NOT NULL) STRICT;
INSERT INTO audit_sequence SELECT IFNULL(MAX(id), 0) FROM tool_audit;
CREATE TRIGGER audit_advance AFTER INSERT ON tool_audit BEGIN
    UPDATE audit_sequence SET last_id = MAX(last_id, NEW.id);
END;
