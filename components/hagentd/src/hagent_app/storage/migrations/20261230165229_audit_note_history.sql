-- Only long notes need more than the request preview. The note view reads
-- the full text, but a page of calls can read the audit rows alone.
CREATE TABLE audit_note_history (
    audit_id INTEGER PRIMARY KEY REFERENCES tool_audit(id) ON DELETE CASCADE,
    full_request TEXT NOT NULL
) STRICT;
