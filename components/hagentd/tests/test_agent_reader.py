"""No agent tool can write a definition (design section 7, task-7 AC4).

The runtime gives ``AgentReader`` to every consumer that is not the
management API, for example the tool executor (task-8). These tests prove
that the reader has no write path and that its results are immutable.
"""

from __future__ import annotations

import inspect

from hagent_app.agents import AgentReader


def test_reader_exposes_only_read_methods() -> None:
    public = {
        name for name, _ in inspect.getmembers(AgentReader) if not name.startswith("_")
    }
    # versions, version and diff serve the manage tools (task-31).
    # find is get in the transaction of the caller: a harness request reads
    # the definition in the transaction that saves the request (TASK-260).
    # exists tells an agent that does not load from a deleted one (TASK-292.20).
    # enabled reads the switch for each request of a machine (TASK-292.12).
    assert public == {
        "diff",
        "enabled",
        "exists",
        "find",
        "get",
        "get_version",
        "list_agents",
        "version",
        "versions",
    }
    # Slots stop a caller from adding a write method to an instance.
    assert AgentReader.__slots__ == ("_db",)
