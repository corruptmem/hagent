- New machine agents start from the default machine image
  `hagent-default` (TASK-210.8). The image is Debian 13 with systemd,
  Python 3.13, uv and the default agent. `deploy/machine/image/build.sh`
  builds it from pinned inputs: a Debian snapshot, a builder container by
  digest, Python packages with hashes and uv with a hash. Two builds give
  the same fingerprint. `deploy/machine/README.md` gives the import
  steps. The setting `machine.image` now defaults to `hagent-default`.
- The default agent runs as the systemd unit `hagent-agent.service`. It
  answers the operator chat over AG-UI, uses the model APIs of the
  channel, runs shell commands in its machine and keeps the chat history
  in its machine. Its starter instructions tell it how to add its own
  services, timers and web pages. The model is the first model of
  `GET /self`, or `HAGENT_AGENT_MODEL` in `/etc/default/hagent-agent`.
- Each service and each login shell in the machine loads
  `/opt/hagent/env`. So the stock OpenAI and Anthropic SDKs and Pydantic
  AI work in the machine without arguments.
