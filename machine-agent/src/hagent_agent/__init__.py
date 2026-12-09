"""The default agent of a hagent machine (TASK-210.8).

The agent runs as the systemd unit ``hagent-agent.service`` in the
machine. It serves AG-UI on a loopback port for the operator chat, uses
the model APIs of the channel, and runs shell commands in the machine.
"""
