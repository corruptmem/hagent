"""The code-agent runner of a machine (TASK-241.1, design-machine section 20).

The runner runs an unchanged code-agent repository inside a machine. It
gives the client library ``hagent`` a transport over the machine channel,
makes local triggers from ``agent.toml``, reads the inbox and calls the
entry function ``handle()`` with the typed invocation values of the code
harness.

- ``supervisor``: the service. It starts one child for each repository.
- ``child``: the process of one repository.
- ``transport``: the tools of the client library on the channel.
- ``triggers``: the time and event triggers of ``agent.toml``.

The package uses only the standard library. Its code runs on the Python of
the image (3.13) and on the Python 3.14 of a repository.
"""
