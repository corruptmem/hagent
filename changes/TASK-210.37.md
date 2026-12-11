- The default agent of a machine now uses the prompt cache of Anthropic models.
  Each call reads the earlier part of the chat at the low price of a cache read.
  Before, each call paid the full input price for the whole history. The cache
  lasts 1 hour. `HAGENT_AGENT_CACHE` in `/etc/default/hagent-agent` changes it to
  `5m` or `off`.
- A turn that nobody waits for and a chat turn of the default agent now have the
  same start of the prompt. So a change between them keeps the prompt cache, for
  Anthropic, OpenAI and OpenRouter models. `post_message` is in each turn, but it
  refuses in a turn that nobody waits for. Such a turn still posts at most one
  message.
- The budget reservation of a machine model call now counts the price of cache
  writes, so it is not below the real cost. The recorded cost counts cache writes
  of 5 minutes and of 1 hour at their own prices. The reservation of an Anthropic
  call with cache marks is higher than before. An agent with Claude Opus 5.5, a
  long history and the default daily budget of 0.50 USD needs a higher budget or
  `HAGENT_AGENT_CACHE=5m`.
- Update the app before the machines. A machine that exists needs the new agent:
  build the image (version 6) and run `deploy/machine/update-agent.sh`.
