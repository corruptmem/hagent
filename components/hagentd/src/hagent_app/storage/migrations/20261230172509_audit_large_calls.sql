-- Group calls by tool and by the first 200 characters of the target.
-- Extract the target once on write for large rows. Small rows and calls
-- from before the upgrade use the same expression when a person reads them.
CREATE VIEW audit_targets AS
SELECT id, substr(CASE
    WHEN NOT json_valid(request) THEN ''
    WHEN tool='ha.call_service' THEN
        COALESCE(json_extract(request, '$.domain'), '') || '.' ||
        COALESCE(json_extract(request, '$.service'), '') ||
        COALESCE(' ' || CAST(COALESCE(json_extract(request, '$.target'),
            json_extract(request, '$.data.entity_id')) AS TEXT), '')
    ELSE CAST(COALESCE(json_extract(request, '$.entity_id'),
        json_extract(request, '$.entity_ids'), json_extract(request, '$.statistic_ids'),
        json_extract(request, '$.path'), json_extract(request, '$.list'),
        json_extract(request, '$.subscribe'), json_extract(request, '$.type'), '') AS TEXT)
    END, 1, 200) AS target
FROM tool_audit;

-- Reading status or trace_id after a large value can require a walk through
-- overflow pages. Keep those two facts next to the short target.
CREATE TABLE audit_large_calls (
    audit_id INTEGER PRIMARY KEY REFERENCES tool_audit(id) ON DELETE CASCADE,
    outside INTEGER NOT NULL,
    result TEXT NOT NULL,
    target TEXT NOT NULL
) STRICT;

CREATE TRIGGER audit_large_insert AFTER INSERT ON tool_audit
WHEN octet_length(NEW.request)>4096 OR octet_length(NEW.previous)>4096 BEGIN
    INSERT INTO audit_large_calls
    SELECT NEW.id, NEW.trace_id IS NULL, NEW.status, target
    FROM audit_targets WHERE id=NEW.id;
END;

CREATE TRIGGER audit_large_finish AFTER UPDATE OF status,trace_id ON tool_audit BEGIN
    UPDATE audit_large_calls SET result=NEW.status, outside=NEW.trace_id IS NULL
    WHERE audit_id=NEW.id;
END;
