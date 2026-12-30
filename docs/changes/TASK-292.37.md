- The default agent saves its chat history with no copy of its instructions, so the file
  is much smaller. When the file does not parse, the next answer in the chat says that the
  earlier context is lost.
- A wrong number in `/srv/agent/settings.env` no longer stops the start of the default
  agent. It uses the default and writes a warning into the journal.
