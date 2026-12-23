-- Task-66.5: the origin of a tool call in the audit log
-- (design-code-first section 10.2).
--
-- origin is 'code' for a call from the code of a code agent through the
-- client library. The executor records each such call, also a read, with
-- the invocation ID of the channel. Other rows have no origin (NULL).

ALTER TABLE tool_audit ADD COLUMN origin TEXT
    CHECK (origin IS NULL OR origin IN ('code'));
