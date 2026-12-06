- Code agents use Pydantic AI Harness 0.79 (Pydantic AI 2.79). When the history of a turn gets too long, the app now clears it in one step and leaves the agent a note. The earlier tool calls and their full results stay in a work log, which the agent can search and read again. This compaction makes no model call and rewrites the prompt cache only once. The old compaction missed its target and broke the cache on each clear. Models that compact at the provider (OpenAI Responses) keep the provider compaction.

- The chat shows the full result of each tool call, also when a compaction or a trimmed result removed it from the history of the agent. A cleared history shows as "Context compacted by a reset", with the note that the agent got.

- The turn compaction model (`models.jobs.compaction`) is no longer used, and its context window no longer lowers the context limit of the turns. The setting stays, so that saved definitions still load.
