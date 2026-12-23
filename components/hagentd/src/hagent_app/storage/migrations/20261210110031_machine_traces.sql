-- TASK-210.18: the OpenTelemetry traces of machine agents (design-machine
-- section 5.11).
--
-- The spans come from the agent and are not trusted. No cost, budget,
-- audit or security value comes from these tables.
--
-- provider_calls and tool_audit get the trace context (trace_id, span_id)
-- of the channel call that made the row: the header traceparent. It only
-- groups the records. It is NULL for each other row.
--
-- machine_traces holds one row for each trace of an agent.
--   item_id      the row ID of the inbox item of the trace, or NULL.
--   first_at     the time of the app at the first record or span.
--   app_records  1 when an app record (an inbox item, a message, a model
--                call or an HA call) has this trace.
--   spans        the stored spans (the triggers keep it).
--   dropped      the dropped spans of the trace, when the row existed.
--
-- machine_spans holds the spans. data is the JSON of the attributes, the
-- events and the links, with addresses in place of the model content. The
-- trace route returns this text as it is. resource and scope are addresses.
-- bytes is the size that counts against the limits.
--
-- machine_model_messages is the message store: each model message of an
-- agent once, by its content address (sha256:), and each resource and scope
-- of the spans once (source:). machine_span_refs holds the messages and the
-- sources of each span. A row goes with its last reference.
--
-- machine_span_counts counts the stored and the dropped spans of each
-- clock hour (UTC), by reason. bytes is the size that the stored spans of
-- the hour wrote. The limits for one hour and one day read it.
--
-- machine_trace_usage holds the bytes of the spans and the messages of each
-- agent. The triggers keep it, so each write and each prune counts.
--
-- Cost: provider_calls and tool_audit are STRICT. SQLite runs a quick
-- check of a STRICT table after each ADD COLUMN, and each partial index
-- reads the table once. They write no row of the old tables, so the WAL
-- does not grow. An older release ignores the columns and the tables, so
-- the change needs no revert.

ALTER TABLE provider_calls ADD COLUMN trace_id TEXT;
ALTER TABLE provider_calls ADD COLUMN span_id TEXT;
CREATE INDEX provider_calls_trace ON provider_calls (agent_id, trace_id)
    WHERE trace_id IS NOT NULL;

ALTER TABLE tool_audit ADD COLUMN trace_id TEXT;
ALTER TABLE tool_audit ADD COLUMN span_id TEXT;
CREATE INDEX tool_audit_trace ON tool_audit (agent_id, trace_id)
    WHERE trace_id IS NOT NULL;

CREATE INDEX machine_messages_trace ON machine_messages (agent_id, trace_id)
    WHERE trace_id IS NOT NULL;

CREATE TABLE machine_traces (
    id INTEGER PRIMARY KEY,
    agent_id TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    item_id INTEGER,
    first_at TEXT NOT NULL,
    last_at TEXT NOT NULL,
    app_records INTEGER NOT NULL DEFAULT 0,
    spans INTEGER NOT NULL DEFAULT 0,
    dropped INTEGER NOT NULL DEFAULT 0,
    UNIQUE (agent_id, trace_id)
) STRICT;

CREATE INDEX machine_traces_agent ON machine_traces (agent_id, first_at, id);
CREATE INDEX machine_traces_last ON machine_traces (last_at);
CREATE INDEX machine_traces_stored ON machine_traces (first_at, id)
    WHERE spans > 0;
CREATE INDEX machine_traces_agent_stored ON machine_traces (agent_id, first_at, id)
    WHERE spans > 0;

CREATE TABLE machine_spans (
    id INTEGER PRIMARY KEY,
    trace INTEGER NOT NULL,
    agent_id TEXT NOT NULL,
    span_id TEXT NOT NULL,
    parent_span_id TEXT,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('unset', 'ok', 'error')),
    status_message TEXT NOT NULL,
    start_ns INTEGER NOT NULL,
    end_ns INTEGER,
    data TEXT NOT NULL,
    resource TEXT,
    scope TEXT,
    refs INTEGER NOT NULL,
    bytes INTEGER NOT NULL,
    UNIQUE (trace, span_id)
) STRICT;

CREATE INDEX machine_spans_start ON machine_spans (start_ns);
CREATE INDEX machine_spans_agent ON machine_spans (agent_id);
CREATE INDEX machine_spans_search ON machine_spans (trace, status, name);

CREATE TABLE machine_model_messages (
    id INTEGER PRIMARY KEY,
    agent_id TEXT NOT NULL,
    address TEXT NOT NULL,
    content TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    UNIQUE (agent_id, address)
) STRICT;

CREATE TABLE machine_span_refs (
    span INTEGER NOT NULL REFERENCES machine_spans (id) ON DELETE CASCADE,
    message INTEGER NOT NULL,
    PRIMARY KEY (span, message)
) STRICT, WITHOUT ROWID;

CREATE INDEX machine_span_refs_message ON machine_span_refs (message);

CREATE TABLE machine_span_counts (
    agent_id TEXT NOT NULL,
    hour TEXT NOT NULL,
    reason TEXT NOT NULL,
    count INTEGER NOT NULL,
    bytes INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (agent_id, hour, reason)
) STRICT;

CREATE TABLE machine_trace_usage (
    agent_id TEXT PRIMARY KEY,
    bytes INTEGER NOT NULL
) STRICT;

CREATE TRIGGER machine_spans_added AFTER INSERT ON machine_spans BEGIN
    UPDATE machine_traces SET spans = spans + 1 WHERE id = NEW.trace;
    INSERT INTO machine_trace_usage (agent_id, bytes)
        VALUES (NEW.agent_id, NEW.bytes)
        ON CONFLICT (agent_id) DO UPDATE SET bytes = bytes + excluded.bytes;
END;

CREATE TRIGGER machine_spans_removed AFTER DELETE ON machine_spans BEGIN
    UPDATE machine_traces SET spans = spans - 1 WHERE id = OLD.trace;
    UPDATE machine_trace_usage SET bytes = bytes - OLD.bytes
        WHERE agent_id = OLD.agent_id;
END;

CREATE TRIGGER machine_model_messages_added
AFTER INSERT ON machine_model_messages BEGIN
    INSERT INTO machine_trace_usage (agent_id, bytes)
        VALUES (NEW.agent_id, NEW.bytes)
        ON CONFLICT (agent_id) DO UPDATE SET bytes = bytes + excluded.bytes;
END;

CREATE TRIGGER machine_model_messages_removed
AFTER DELETE ON machine_model_messages BEGIN
    UPDATE machine_trace_usage SET bytes = bytes - OLD.bytes
        WHERE agent_id = OLD.agent_id;
END;

-- The inbox items that exist already: the turn list shows them.
INSERT INTO machine_traces (agent_id, trace_id, item_id, first_at, last_at,
    app_records)
SELECT agent_id, trace_id, id, created_at, updated_at, 1 FROM machine_inbox
WHERE true
ON CONFLICT (agent_id, trace_id) DO NOTHING;

-- The messages that have a trace already. The work of the agent itself has
-- no inbox item.
INSERT INTO machine_traces (agent_id, trace_id, first_at, last_at, app_records)
SELECT agent_id, trace_id, MIN(created_at), MAX(created_at), 1
FROM machine_messages WHERE trace_id IS NOT NULL GROUP BY agent_id, trace_id
ON CONFLICT (agent_id, trace_id) DO UPDATE SET
    last_at = MAX(last_at, excluded.last_at);
