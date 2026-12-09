- Machine harness, model and HA APIs (TASK-210.4): a machine calls models
  with a stock OpenAI or Anthropic SDK or Pydantic AI and only a base URL
  change. The channel serves OpenAI chat completions, responses and the
  model list, and Anthropic messages (for the direct Anthropic provider of
  TASK-195), with streams that pass through unbuffered. The model name is
  a model key such as `openai/gpt-5.2` or
  `openrouter/anthropic/claude-sonnet-5.5`. The app adds its own key,
  checks the allowed models of the machine harness, reserves the cost
  before the call and records it after. The call pays from the agent and
  from the budget of the machine harness; a spent budget refuses with HTTP
  402 before the provider, also for a call that the operator asked for. No
  key reaches the machine. The channel also serves a subset of the HA REST
  and WebSocket APIs (states, services, service calls, history, logbook,
  event and entity subscriptions, registry lists) through the scope check
  of the agent: lists and event streams hold only entities in the read
  scope, each event is checked against the scope at that time, service
  calls go through the tool executor, and each call has an audit row with
  the origin `machine`. `GET /self` shows the spend of today and the
  number of HA entities in the scope, and `GET /self/scope` lists the
  scope.
- Machine channel details (TASK-210.4): a model stream with no usage, or a
  stream that ends early, pays an estimate of its streamed output. A
  provider error such as 503 passes with its own retry headers, so the SDK
  can retry it. The channel refuses the OpenRouter fields `models` and
  `route`, because they can serve a model that the harness does not allow.
  The logbook hides a cause outside the scope. The audit table gets one
  new column; the migration reads the table once and does not rewrite it.
