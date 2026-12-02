- Code agents: compaction before the prompt cache expires (TASK-99). When
  no turn is due before the provider prompt cache of the conversation
  expires, the app compacts the conversation shortly before that time.
  The compaction request is the request of the conversation, so the
  provider reads the history at the cached price, and the next turn
  starts from a smaller history. A cost model with the prices of the
  meter decides for each conversation. Only the provider compaction
  (OpenAI Responses) reads the cache, so only it runs before the expiry.
  The compaction never runs during a turn or before a due wake, goes
  through the meter and the daily budget, and shows as the event
  `cache_compaction` and a chat note. The capability flag
  `capabilities.cache_expiry_compaction` turns it off.
