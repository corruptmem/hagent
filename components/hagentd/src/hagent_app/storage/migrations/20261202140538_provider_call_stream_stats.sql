-- TASK-110: the stream statistics of each provider call.
--
-- A failed streamed call often has no usage event. The trace then cannot
-- tell a request that hung from a stream that ran for a long time.
--
-- - stream_stats: JSON, or NULL. The meter writes it (providers/chat.py
--   gives the fields). {"streamed": false} marks an unstreamed call, for
--   example a native compaction. A streamed call gives the event count,
--   the first and last event times, the silent seconds at the end, the
--   parts by kind, the received bytes and an estimate of the output
--   tokens.
-- - A row of an earlier release, and a call outside the chat model (for
--   example an embedding), has NULL.

ALTER TABLE provider_calls ADD COLUMN stream_stats TEXT;
