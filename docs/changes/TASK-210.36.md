- The default agent of a machine now calls OpenAI models with the Responses
  API. Newer OpenAI models refuse tools in chat completions, so a machine agent
  could not use them. OpenAI stores no response. The reasoning of the model
  continues over tool calls and turns. The chat history stays after the update
  and after a change of the model. The agent also uses the reasoning effort of
  the chat model now. A machine that exists needs the new agent: see "Update an
  agent that exists" in `components/default-template/README.md`.
- The chat and the machine screen of a machine agent now show why no model call
  works: a spent budget, a chat model that is not callable, or a call that the
  provider refuses, for example because its account has no credit. They also
  show how many inbox items wait. Before, the items failed again every 10
  minutes, and the operator saw nothing.
- The cost of an OpenAI Responses stream that fails or hits its output limit is
  now the real cost, not an estimate. The record of a model call of a machine
  now has the error that a provider sends inside an open stream.
- When the provider refuses the saved chat history of the default agent of a
  machine, the agent continues with a smaller history, or with a new one when
  nothing else works. It tells the operator once what it lost. Before, each
  later turn failed. A message or a tool output that the provider refuses does
  not stay in the history.
- An invocation of a machine agent with an Anthropic model now gets a real
  result for a result schema that does not name its properties. Newer models
  could return only an empty object.
