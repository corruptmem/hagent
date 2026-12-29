"""The default agent of a hagent machine.

The agent runs as a systemd service in the machine. It reads its inbox from
the channel, uses the model APIs of the channel, and runs shell commands in
the machine. The README of this repository describes it.

- ``worker``: the inbox loop, the leases and the end of each item.
- ``turns``: one run of the Pydantic AI agent.
- ``answer``: the answer that grows in the chat.
- ``tools``: the tools and the steps of the chat.
- ``files``: the tool that shows an image or a PDF to the model.
- ``prompts``: the user prompt of each item kind.
- ``metadata``: the brief and the skills of ``/hagent/run``.
- ``models``, ``telemetry``, ``history``, ``settings``.
"""
