- The default agent runs as the systemd unit `hagent-agent.service`. It
  answers the operator chat over AG-UI, uses the model APIs of the
  channel, runs shell commands in its machine and keeps the chat history
  in its machine. Its starter instructions tell it how to add its own
  services, timers and web pages. The model is the first model of
  `GET /self`, or `HAGENT_AGENT_MODEL` in `/etc/default/hagent-agent`.
- Each service and each login shell in the machine loads
  `/opt/hagent/env`. So the stock OpenAI and Anthropic SDKs and Pydantic
  AI work in the machine without arguments.
