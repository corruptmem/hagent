- Removed the code-agent runner (`hagent_runner`), its unit in the machine
  image, the client library `hagent` and its generator. A machine that exists
  keeps its files. An agent that needs these programs keeps its own copy.
- Removed `update-agent.sh`. The app and this repository never change the agent
  of a machine that exists.
- Removed the tools `llm.*`, `knowledge.*`, `operator.ask` and
  `operator.request_call`. Only the client library called them. An agent calls
  a model through the `/llm` paths of the channel, as before.
