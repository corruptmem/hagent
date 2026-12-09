- A provider call that can have cost money but reports no usage now
  records an estimate (`cost_source` `estimated`), not cost 0 (`none`).
  This covers a cancelled or timed-out unstreamed request (chat with
  streaming off, compaction, decision, embedding), a stream that a cancel
  or a timeout ends before its first chunk, a transport error after the
  request left the app, a 2xx response that does not parse, and an error
  event inside an open stream with no visible output (for example after hidden reasoning). The estimate is the
  input of the reservation at the uncached input rate, plus the streamed
  output estimate, at most the reservation. A connection that never sent
  the request and an HTTP error before the stream opens still cost
  nothing.
