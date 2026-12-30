"""SQL access for agents and definition versions.

Each function takes an open connection and runs on the database worker
thread (``Database.run``). Functions that write use one transaction, so a
failure leaves no partial change.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from hagent_app.agents.bounds import (
    MAX_SUB_AGENTS,
    MAX_TREE_SUB_AGENTS,
    ancestor_errors,
)
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import (
    Agent,
    AgentNotFoundError,
    AgentVersion,
    Change,
    DefinitionInvalidError,
    FieldChange,
    NameConflictError,
    ResetKeep,
    SubAgentLimitError,
    VersionConflictError,
    VersionNotFoundError,
)
from hagent_app.common.people import Person, person_fields
from hagent_app.harness.descriptor import DESCRIPTORS, Feature, has
from hagent_app.json_schema import SchemaRefusedError, safe_validator
from hagent_app.storage import transaction

_AGENT_SELECT = """
SELECT a.id, a.name, a.enabled, a.current_version, a.created_at, a.updated_at,
       a.parent_agent_id,
       v.definition
FROM agents a
JOIN agent_versions v ON v.agent_id = a.id AND v.version = a.current_version
"""


def _kind_filter() -> tuple[str, list[str]]:
    """The SQL condition and its arguments that keep the agents of a
    registered harness (TASK-255.3). A stored agent of a removed kind
    (``pipeline`` or ``code``) stays in the database, but no read returns
    it, so it cannot stop the app start or the agent list.
    ``unsupported_agents`` lists it."""
    kinds = list(DESCRIPTORS.kinds())
    return f"a.kind IN ({', '.join('?' * len(kinds))})", kinds


_VERSION_SELECT = """
SELECT agent_id, version, definition, change, source_agent_id, source_version,
       created_at, note, request_id, user_id, user_name
FROM agent_versions
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _new_id() -> str:
    return uuid.uuid4().hex


def validation_details(err: ValidationError) -> list[dict[str, Any]]:
    """The errors of a pydantic validation, in the API error format."""
    return [
        {"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]}
        for e in err.errors(include_url=False, include_context=False)
    ]


def parse_definition(text: str | bytes) -> AgentDefinition:
    """Parse and validate a definition. Raise ``DefinitionInvalidError``."""
    try:
        return AgentDefinition.from_json(text)
    except ValidationError as err:
        msg = "the agent definition is not valid"
        raise DefinitionInvalidError(msg, validation_details(err)) from err


# ----------------------------------------------------------------- reads


def _agent(row: sqlite3.Row) -> Agent:
    definition = AgentDefinition.from_json(row["definition"])
    return Agent(
        id=row["id"],
        name=row["name"],
        enabled=bool(row["enabled"]),
        version=row["current_version"],
        definition=definition,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        parent_agent_id=row["parent_agent_id"],
    )


def _version(row: sqlite3.Row) -> AgentVersion:
    return AgentVersion(
        agent_id=row["agent_id"],
        version=row["version"],
        definition=AgentDefinition.from_json(row["definition"]),
        change=row["change"],
        source_agent_id=row["source_agent_id"],
        source_version=row["source_version"],
        created_at=row["created_at"],
        note=row["note"],
        request_id=row["request_id"],
        user_id=row["user_id"],
        user_name=row["user_name"],
    )


def list_agents(conn: sqlite3.Connection) -> list[Agent]:
    """Every live agent of a registered harness, sorted by name."""
    kind, args = _kind_filter()
    rows = conn.execute(
        _AGENT_SELECT + f" WHERE a.deleted_at IS NULL AND {kind}"
        " ORDER BY a.name COLLATE NOCASE",
        args,
    ).fetchall()
    return [_agent(r) for r in rows]


def enabled(conn: sqlite3.Connection, agent_id: str) -> bool:
    """Whether the agent is live and on."""
    return (
        conn.execute(
            "SELECT 1 FROM agents WHERE id = ? AND enabled = 1 AND deleted_at IS NULL",
            (agent_id,),
        ).fetchone()
        is not None
    )


def find_agent(conn: sqlite3.Connection, agent_id: str) -> Agent | None:
    """The live agent with this ID, or ``None``. An agent of a removed
    kind reads as ``None``."""
    kind, args = _kind_filter()
    row = conn.execute(
        _AGENT_SELECT + f" WHERE a.id = ? AND a.deleted_at IS NULL AND {kind}",
        (agent_id, *args),
    ).fetchone()
    return _agent(row) if row is not None else None


def unsupported_agents(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """The live agents of a kind that no harness takes (TASK-255.3), sorted
    by name: the ID, the name and the kind of each."""
    kind, args = _kind_filter()
    rows = conn.execute(
        "SELECT a.id, a.name, a.kind FROM agents a WHERE a.deleted_at IS NULL "  # noqa: S608 - fixed clauses
        f"AND NOT {kind} ORDER BY a.name COLLATE NOCASE",
        args,
    ).fetchall()
    return [{"id": r["id"], "name": r["name"], "kind": r["kind"]} for r in rows]


def get_agent(conn: sqlite3.Connection, agent_id: str) -> Agent:
    """The live agent with this ID. Raise ``AgentNotFoundError``."""
    agent = find_agent(conn, agent_id)
    if agent is None:
        msg = f"no agent with ID {agent_id!r}"
        raise AgentNotFoundError(msg)
    return agent


def find_version(
    conn: sqlite3.Connection, agent_id: str, version: int
) -> AgentVersion | None:
    """One version, also of a deleted agent, or ``None``."""
    row = conn.execute(
        _VERSION_SELECT + " WHERE agent_id = ? AND version = ?", (agent_id, version)
    ).fetchone()
    return _version(row) if row is not None else None


def get_version(conn: sqlite3.Connection, agent_id: str, version: int) -> AgentVersion:
    """One version of a live agent. Raise if it does not exist."""
    get_agent(conn, agent_id)
    found = find_version(conn, agent_id, version)
    if found is None:
        msg = f"agent {agent_id!r} has no version {version}"
        raise VersionNotFoundError(msg)
    return found


def list_versions(conn: sqlite3.Connection, agent_id: str) -> list[AgentVersion]:
    """Every version of a live agent, newest first."""
    get_agent(conn, agent_id)
    rows = conn.execute(
        _VERSION_SELECT + " WHERE agent_id = ? ORDER BY version DESC", (agent_id,)
    ).fetchall()
    return [_version(r) for r in rows]


def ancestors(conn: sqlite3.Connection, agent_id: str) -> list[Agent]:
    """The live ancestors of an agent, the parent first (task-51.5).

    Raise ``AgentNotFoundError`` when an ancestor is deleted: a sub-agent
    of a deleted agent has no parent to answer to.
    """
    found: list[Agent] = []
    seen = {agent_id}
    row = conn.execute(
        "SELECT parent_agent_id FROM agents WHERE id = ?", (agent_id,)
    ).fetchone()
    parent_id = None if row is None else row["parent_agent_id"]
    while parent_id is not None:
        if parent_id in seen:
            msg = f"the parent chain of agent {agent_id!r} has a loop"
            raise AgentNotFoundError(msg)
        seen.add(parent_id)
        parent = find_agent(conn, parent_id)
        if parent is None:
            msg = f"the parent {parent_id!r} of agent {agent_id!r} is deleted"
            raise AgentNotFoundError(msg)
        found.append(parent)
        parent_id = parent.parent_agent_id
    return found


def sub_agents(conn: sqlite3.Connection, parent_id: str) -> list[Agent]:
    """The live sub-agents of an agent (its children), sorted by name."""
    kind, args = _kind_filter()
    rows = conn.execute(
        _AGENT_SELECT + f" WHERE a.parent_agent_id = ? AND a.deleted_at IS NULL"
        f" AND {kind} ORDER BY a.name COLLATE NOCASE",
        (parent_id, *args),
    ).fetchall()
    return [_agent(r) for r in rows]


def descendant_ids(conn: sqlite3.Connection, agent_id: str) -> list[str]:
    """The IDs of every sub-agent below an agent, also deleted ones."""
    rows = conn.execute(
        "WITH RECURSIVE tree(id) AS ("
        " SELECT id FROM agents WHERE parent_agent_id = ?"
        " UNION SELECT a.id FROM agents a JOIN tree t ON a.parent_agent_id = t.id"
        ") SELECT id FROM tree",
        (agent_id,),
    ).fetchall()
    return [r["id"] for r in rows]


def _check_tree_size(conn: sqlite3.Connection, parent_id: str) -> None:
    """Raise ``SubAgentLimitError`` when the parent or its tree is full."""
    children = conn.execute(
        "SELECT COUNT(*) FROM agents WHERE parent_agent_id = ? AND deleted_at IS NULL",
        (parent_id,),
    ).fetchone()[0]
    if children >= MAX_SUB_AGENTS:
        msg = f"an agent has at most {MAX_SUB_AGENTS} sub-agents; delete one first"
        raise SubAgentLimitError(msg)
    chain = ancestors(conn, parent_id)
    top = chain[-1].id if chain else parent_id
    live = {a.id for a in list_agents(conn)}
    tree = [d for d in descendant_ids(conn, top) if d in live]
    if len(tree) >= MAX_TREE_SUB_AGENTS:
        msg = (
            f"the tree of the top agent has {len(tree)} sub-agents; the most is "
            f"{MAX_TREE_SUB_AGENTS}"
        )
        raise SubAgentLimitError(msg)


def _check_bounds(
    conn: sqlite3.Connection,
    parent_id: str,
    definition: AgentDefinition,
) -> None:
    """Raise ``DefinitionInvalidError`` if the core passes an ancestor's."""
    parent = get_agent(conn, parent_id)
    chain = [parent, *ancestors(conn, parent_id)]
    errors = ancestor_errors(chain, definition)
    if errors:
        msg = "the sub-agent core passes the core of its parent"
        raise DefinitionInvalidError(msg, errors)


# ---------------------------------------------------------------- writes


def _check_peers(
    conn: sqlite3.Connection, agent_id: str, definition: AgentDefinition
) -> None:
    """Check the peer lists against the agent table (task-55).

    Each ID must name an agent that is not the agent itself and not a
    sub-agent. The ID of a deleted agent passes, so that a restore of an
    old version still works; the peer service refuses a message to or from
    it (``peer_not_found``), and the definition editor flags it.
    """
    errors: list[dict[str, Any]] = []
    for key in ("send_to", "accept_from"):
        for i, peer_id in enumerate(getattr(definition.peers, key)):
            loc = ["peers", key, i]
            if peer_id == agent_id:
                errors.append(
                    {
                        "loc": loc,
                        "msg": "an agent is not its own peer",
                        "type": "peer_self",
                    }
                )
                continue
            row = conn.execute(
                "SELECT parent_agent_id FROM agents WHERE id = ?", (peer_id,)
            ).fetchone()
            if row is None:
                errors.append(
                    {
                        "loc": loc,
                        "msg": f"no agent with ID {peer_id!r}",
                        "type": "peer_not_found",
                    }
                )
            elif row["parent_agent_id"] is not None:
                errors.append(
                    {
                        "loc": loc,
                        "msg": "a sub-agent is not a peer; only its parent talks to it",
                        "type": "peer_sub_agent",
                    }
                )
    if errors:
        msg = "the agent definition is not valid"
        raise DefinitionInvalidError(msg, errors)


def _check_kind(current: Agent, definition: AgentDefinition) -> None:
    """Raise ``DefinitionInvalidError`` if ``definition`` changes the kind."""
    if definition.kind != current.definition.kind:
        msg = "the kind of an agent cannot change"
        raise DefinitionInvalidError(
            msg, [{"loc": ["kind"], "msg": msg, "type": "kind_fixed"}]
        )


def _insert_version(  # noqa: PLR0913, PLR0917 - one argument per column
    conn: sqlite3.Connection,
    agent_id: str,
    version: int,
    definition: AgentDefinition,
    change: Change,
    now: str,
    source: tuple[str, int] | None,
    person: Person | None,
) -> None:
    who = person_fields(person)
    conn.execute(
        "INSERT INTO agent_versions (agent_id, version, definition, change, "
        "source_agent_id, source_version, created_at, user_id, user_name) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            agent_id,
            version,
            definition.to_json(),
            change,
            source[0] if source else None,
            source[1] if source else None,
            now,
            who["user_id"],
            who["user_name"],
        ),
    )


def _check_result_schema(definition: AgentDefinition) -> None:
    """Refuse a result schema that the safe validator refuses (``json_schema.py``).

    The check runs at save time only, not when the app loads a stored
    definition: a stored schema that a later rule refuses still loads, and
    its calls fail with the reason.
    """
    schema = definition.result.schema_
    if schema is None:
        return
    try:
        safe_validator(dict(schema))
    except SchemaRefusedError as err:
        msg = f"the result schema is refused: {err}"
        raise DefinitionInvalidError(
            msg,
            [{"loc": ["result", "schema"], "msg": str(err), "type": err.code}],
        ) from err


def _name_conflict(name: str) -> NameConflictError:
    return NameConflictError(f"another agent has the name {name!r}")


def create_agent(  # noqa: PLR0913 - keyword-only options
    conn: sqlite3.Connection,
    definition: AgentDefinition,
    *,
    change: Change = "create",
    source: tuple[str, int] | None = None,
    parent_agent_id: str | None = None,
    person: Person | None = None,
    also: Callable[[sqlite3.Connection, str], None] | None = None,
    adopt: str | None = None,
) -> Agent:
    """Create an agent and version 1.

    ``also`` writes the rows of a caller in the same transaction, with the
    ID of the new agent: the image of a machine agent (TASK-264.2). Its
    error rolls the create back.

    ``parent_agent_id`` makes a sub-agent of that live agent (task-51.5).
    The core must stay inside the core of each ancestor
    (``agents/bounds.py``), else ``DefinitionInvalidError``.

    ``adopt`` is the ID of the agent of a machine that the database does not
    know (TASK-292.8). The new agent gets this ID and is off.
    """
    agent_id, now = adopt or _new_id(), _now()
    _check_result_schema(definition)
    if parent_agent_id is not None and not has(definition, Feature.SUB_AGENT):
        msg = f"a {definition.kind} agent cannot be a sub-agent"
        raise DefinitionInvalidError(
            msg, [{"loc": ["kind"], "msg": msg, "type": "kind_not_allowed"}]
        )
    with transaction(conn):
        if parent_agent_id is not None:
            _check_tree_size(conn, parent_agent_id)
        try:
            conn.execute(
                "INSERT INTO agents (id, name, enabled, current_version, "
                "created_at, updated_at, parent_agent_id) "
                "VALUES (?, ?, ?, 1, ?, ?, ?)",
                (
                    agent_id,
                    definition.name,
                    int(adopt is None),
                    now,
                    now,
                    parent_agent_id,
                ),
            )
        except sqlite3.IntegrityError as err:
            raise _name_conflict(definition.name) from err
        _check_peers(conn, agent_id, definition)
        if parent_agent_id is not None:
            _check_bounds(conn, parent_agent_id, definition)
        _insert_version(conn, agent_id, 1, definition, change, now, source, person)
        if also is not None:
            also(conn, agent_id)
    return get_agent(conn, agent_id)


def update_agent(  # noqa: PLR0913
    conn: sqlite3.Connection,
    agent_id: str,
    definition: AgentDefinition,
    *,
    base_version: int | None = None,
    change: Change = "edit",
    source_version: int | None = None,
    person: Person | None = None,
) -> tuple[Agent, bool]:
    """Add a new version. Return the agent and whether a version was added.

    A definition that equals the current one adds no version.
    """
    with transaction(conn):
        changed = save_version(
            conn,
            agent_id,
            definition,
            base_version=base_version,
            change=change,
            source_version=source_version,
            person=person,
        )
    return get_agent(conn, agent_id), changed


def save_version(  # noqa: PLR0913
    conn: sqlite3.Connection,
    agent_id: str,
    definition: AgentDefinition,
    *,
    base_version: int | None = None,
    change: Change = "edit",
    source_version: int | None = None,
    person: Person | None = None,
    note: str | None = None,
    request_id: str | None = None,
) -> bool:
    """``update_agent`` in the transaction of the caller. Return whether a
    version was added. ``note`` and ``request_id`` say why the version
    exists (TASK-210.17)."""
    current = get_agent(conn, agent_id)
    _check_base(current, base_version)
    # Every write path passes here: the API, the manage tools, restore,
    # reset and the approval of a harness request.
    _check_kind(current, definition)
    _check_result_schema(definition)
    _check_peers(conn, agent_id, definition)
    if current.parent_agent_id is not None:
        # Every write path of a sub-agent core passes here: the API, the
        # manage tools, restore, reset and the sub-agent tools.
        _check_bounds(
            conn,
            current.parent_agent_id,
            definition,
        )
    if definition.to_json() == current.definition.to_json():
        return False
    version, now = current.version + 1, _now()
    try:
        conn.execute(
            "UPDATE agents SET name = ?, current_version = ?, updated_at = ? "
            "WHERE id = ?",
            (definition.name, version, now, agent_id),
        )
    except sqlite3.IntegrityError as err:
        raise _name_conflict(definition.name) from err
    source = (agent_id, source_version) if source_version is not None else None
    _insert_version(conn, agent_id, version, definition, change, now, source, person)
    if note is not None or request_id is not None:
        # Only the approval of a harness request says why (TASK-210.17).
        conn.execute(
            "UPDATE agent_versions SET note = ?, request_id = ? "
            "WHERE agent_id = ? AND version = ?",
            (note, request_id, agent_id, version),
        )
    return True


def restore_version(
    conn: sqlite3.Connection,
    agent_id: str,
    version: int,
    *,
    base_version: int | None = None,
    person: Person | None = None,
) -> tuple[Agent, bool]:
    """Add a new version with the content of an earlier version.

    The stored definition is validated again, because the rules can
    have changed since the version was written.
    """
    old = conn.execute(
        "SELECT definition FROM agent_versions WHERE agent_id = ? AND version = ?",
        (agent_id, version),
    ).fetchone()
    get_agent(conn, agent_id)
    if old is None:
        msg = f"agent {agent_id!r} has no version {version}"
        raise VersionNotFoundError(msg)
    definition = parse_definition(old["definition"])
    return update_agent(
        conn,
        agent_id,
        definition,
        base_version=base_version,
        change="restore",
        source_version=version,
        person=person,
    )


def reset_target(
    conn: sqlite3.Connection,
    agent_id: str,
    defaults: dict[str, Any],
    keep: ResetKeep,
) -> tuple[Agent, AgentDefinition]:
    """The live agent and the definition that "Reset to default" saves.

    The target is ``defaults`` (the new-agent defaults) with the name
    of the agent when ``keep`` says so.
    """
    agent = get_agent(conn, agent_id)
    data = json.loads(json.dumps(defaults))
    # The kind is fixed.
    data["kind"] = agent.definition.kind
    if keep.name:
        data["name"] = agent.name
    try:
        target = AgentDefinition.model_validate(data, strict=False, by_alias=True)
    except ValidationError as err:
        msg = "the agent definition is not valid"
        raise DefinitionInvalidError(msg, validation_details(err)) from err
    return agent, target


def _copy_name(conn: sqlite3.Connection, name: str) -> str:
    base = f"{name[:56]} (copy)"
    candidate, n = base, 1
    while conn.execute(
        "SELECT 1 FROM agents WHERE name = ? COLLATE NOCASE AND deleted_at IS NULL",
        (candidate,),
    ).fetchone():
        n += 1
        candidate = f"{base[:60]} {n}"
    return candidate


def _check_base(agent: Agent, base_version: int | None) -> None:
    if base_version is not None and base_version != agent.version:
        msg = (
            f"the current version is {agent.version}, "
            f"not the base version {base_version}"
        )
        raise VersionConflictError(msg, {"current_version": agent.version})


def copy_agent(  # noqa: PLR0913 - keyword-only options
    conn: sqlite3.Connection,
    agent_id: str,
    name: str | None,
    *,
    base_version: int | None = None,
    person: Person | None = None,
    also: Callable[[sqlite3.Connection, str], None] | None = None,
) -> Agent:
    """Create a new agent from the current definition of another agent.

    The copy has no ``machine.repos`` (TASK-241.7):
    one remote holds the repositories of one agent, and two agents that push
    to one remote refuse each other. With
    ``base_version``, the source must be at that version: the copy then
    holds exactly that definition. The copy of a sub-agent is a sub-agent
    of the same parent, so it stays under the same guardrails. ``also`` is
    the one of ``create_agent``.
    """
    source = get_agent(conn, agent_id)
    _check_base(source, base_version)
    data = source.definition.to_data()
    data["name"] = name if name is not None else _copy_name(conn, source.name)
    # The remotes of the mirrors of a machine (TASK-241.7).
    machine = data.get("machine")
    if isinstance(machine, dict):
        machine.pop("repos", None)
    try:
        definition = AgentDefinition.model_validate(data, strict=False, by_alias=True)
    except ValidationError as err:
        msg = "the agent definition is not valid"
        raise DefinitionInvalidError(msg, validation_details(err)) from err

    def write(conn: sqlite3.Connection, new_id: str) -> None:
        # The saved model and effort of a machine are not in its definition
        # (TASK-247). The copy starts from the image of the source, which can read
        # them.
        conn.execute(
            "INSERT INTO machine_legacy_models (agent_id, model_key, effort)"
            " SELECT ?, model_key, effort FROM machine_legacy_models"
            " WHERE agent_id = ?",
            (new_id, source.id),
        )
        if also is not None:
            also(conn, new_id)

    return create_agent(
        conn,
        definition,
        change="copy",
        source=(source.id, source.version),
        parent_agent_id=source.parent_agent_id,
        person=person,
        also=write,
    )


def set_enabled(
    conn: sqlite3.Connection,
    agent_id: str,
    enabled: bool,
    *,
    base_version: int | None = None,
    expect_enabled: bool | None = None,
) -> Agent:
    """Turn the agent on or off. This adds no definition version.

    ``base_version`` and ``expect_enabled`` are checked in the same
    transaction as the write (``VersionConflictError``).
    """
    with transaction(conn):
        current = get_agent(conn, agent_id)
        _check_base(current, base_version)
        if expect_enabled is not None and current.enabled != expect_enabled:
            msg = "the agent was turned on or off"
            raise VersionConflictError(msg, {"enabled": current.enabled})
        conn.execute(
            "UPDATE agents SET enabled = ?, updated_at = ? WHERE id = ?",
            (int(enabled), _now(), agent_id),
        )
    return get_agent(conn, agent_id)


def delete_agent(
    conn: sqlite3.Connection,
    agent_id: str,
    *,
    base_version: int | None = None,
) -> list[str]:
    """Delete an agent.

    The agent row and its versions stay for history, marked as deleted.
    The live sub-agents below the agent go too (task-51.5). Return the IDs of
    every deleted agent, the agent first.
    """
    with transaction(conn):
        agent = get_agent(conn, agent_id)
        _check_base(agent, base_version)
        doomed = [agent] + [
            a
            for a in (find_agent(conn, d) for d in descendant_ids(conn, agent_id))
            if a is not None
        ]
        for one in doomed:
            _delete_one(conn, one)
    return [a.id for a in doomed]


def _delete_one(conn: sqlite3.Connection, agent: Agent) -> None:
    now = _now()
    conn.execute(
        "UPDATE agents SET enabled = 0, deleted_at = ?, updated_at = ? WHERE id = ?",
        (now, now, agent.id),
    )
    # Managed outputs (task-64) belong to the agent: the integration removes
    # the agent device, and so their entities.
    conn.execute("DELETE FROM managed_outputs WHERE agent_id = ?", (agent.id,))
    conn.execute("DELETE FROM managed_inputs WHERE agent_id = ?", (agent.id,))
    # Their devices (TASK-137) go with them.
    conn.execute("DELETE FROM managed_devices WHERE agent_id = ?", (agent.id,))
    # Their write history (TASK-111) goes with them, in the background prune
    # of the rows of deleted agents (TASK-219, agents/retention.py): one
    # agent can have many writes.
    # The ports and the sandbox origin of a machine agent (TASK-210.5): the
    # machine goes with the agent. The agent retention deletes its runs
    # (agents/retention.py).
    conn.execute("DELETE FROM machine_ports WHERE agent_id = ?", (agent.id,))
    conn.execute("DELETE FROM machine_origins WHERE agent_id = ?", (agent.id,))
    # The webhook decisions of the operator (TASK-210.6). The agent
    # retention deletes the call records.
    conn.execute("DELETE FROM machine_port_optins WHERE agent_id = ?", (agent.id,))
    # The version records and the backup exclusions (TASK-210.7): the
    # snapshots go with the machine.
    conn.execute("DELETE FROM machine_versions WHERE agent_id = ?", (agent.id,))
    conn.execute("DELETE FROM machine_reverts WHERE agent_id = ?", (agent.id,))
    conn.execute("DELETE FROM machine_provisioned WHERE agent_id = ?", (agent.id,))
    conn.execute("DELETE FROM machine_backup WHERE agent_id = ?", (agent.id,))
    # The registered repositories (TASK-241.7). The machine component
    # deletes their mirrors.
    conn.execute("DELETE FROM machine_repos WHERE agent_id = ?", (agent.id,))
    # The changes that programs proposed (TASK-274.4). Their stores go too.
    conn.execute("DELETE FROM outside_proposals WHERE agent_id = ?", (agent.id,))
    # The agent leaves its rooms (TASK-268.2). Its messages stay with its name.
    conn.execute("DELETE FROM room_members WHERE agent_id = ?", (agent.id,))
    conn.execute("DELETE FROM room_hearing WHERE agent_id = ?", (agent.id,))
    conn.execute("DELETE FROM room_wakes WHERE agent_id = ?", (agent.id,))


# ------------------------------------------------------------------ diff


def flatten_paths(value: Any, prefix: str, out: dict[str, Any]) -> None:
    """Flatten JSON data into dotted field paths and their values.

    A list counts as one value. A mapping with a key that holds a dot, or
    an empty key, also counts as one value: so each path splits in one way
    only, and two different values never give the same paths (task-31.2
    review L2).
    """
    if (
        isinstance(value, Mapping)
        and value
        and all(isinstance(k, str) and k and "." not in k for k in value)
    ):
        for key, item in value.items():
            flatten_paths(item, f"{prefix}.{key}" if prefix else key, out)
    else:
        out[prefix] = value


def diff_definitions(old: AgentDefinition, new: AgentDefinition) -> list[FieldChange]:
    """The changed fields, sorted by path. A list counts as one value."""
    a: dict[str, Any] = {}
    b: dict[str, Any] = {}
    flatten_paths(old.to_data(), "", a)
    flatten_paths(new.to_data(), "", b)
    return [
        FieldChange(path, a.get(path), b.get(path))
        for path in sorted(a.keys() | b.keys())
        if a.get(path) != b.get(path)
    ]


def agent_kinds(conn: sqlite3.Connection) -> dict[str, str]:
    """The kind of each agent, also of a deleted one (TASK-208.4). The
    trigger ``agents_kind_on_create`` sets ``agents.kind`` from version 1."""
    return {str(r[0]): str(r[1]) for r in conn.execute("SELECT id, kind FROM agents")}
