- Machine agents: the spec of the machine harness replaces AG-UI
  (TASK-210.15, ADR 2026-12-10). The agent posts messages, steps and
  questions to its chat, declares composer options, and reads its work
  from an inbox that it pulls. It asks for more HA scope with a harness
  request that the operator approves in full or in part, or denies, in
  the chat. It sends OTel traces to an OTLP endpoint on the channel. The
  `agui` and `mcp` port modes go. This is a documentation change: TASK-210.16 to TASK-210.19
  build it.
