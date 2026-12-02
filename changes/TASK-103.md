- Chat: OpenAI requests that reason ask for detailed reasoning summaries
  (TASK-103). `auto` often gave no summary text. A model that refuses
  `detailed` falls back to `auto`, then to no summary. A request that does
  not reason gets no summary setting. In the transcript, a thinking part
  without text shows only the label "Thinking", with nothing to open. An
  opened reasoning summary shows as Markdown, with the safe renderer of
  the chat reply, in a muted style.
