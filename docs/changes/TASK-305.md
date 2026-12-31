- The app has no chat-model client of its own any more (TASK-305). No part of the
  app used it: a machine agent calls its models through the channel. The app
  no longer installs the packages `anthropic`, `openai`, `tiktoken` and their
  dependencies, so it starts faster and uses less memory. The five `retry_*` options
  of the section `router` have no effect. The app ignores them with a warning.
