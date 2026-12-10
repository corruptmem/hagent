"""The default agent of a hagent machine (TASK-210.8, TASK-210.19).

The agent runs as the systemd unit ``hagent-agent.service`` in the
machine. It reads its inbox from the channel, uses the model APIs of the
channel, and runs shell commands in the machine. ``docs/design-machine.md``
section 3.5 describes it.

- ``worker``: the inbox loop, the leases and the end of each item.
- ``turns``: one run of the Pydantic AI agent.
- ``answer``: the answer that grows in the chat.
- ``tools``: the tools and the steps of the chat.
- ``prompts``: the user prompt of each item kind.
- ``metadata``: the brief and the skills of ``/hagent``.
- ``models``, ``telemetry``, ``history``, ``settings``, ``shell``.
"""
