"""SQL access for agents, definition versions and private store records.

Each function takes an open connection and runs on the database worker
thread (``Database.run``). Functions that write use one transaction, so a
failure leaves no partial change.
"""

from __future__ import annotations

import json
import re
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
from hagent_app.agents.definition import AgentDefinition, KnowledgeAttachment
from hagent_app.agents.models import (
    Agent,
    AgentNotFoundError,
    AgentVersion,
    Change,
    DefinitionInvalidError,
    FieldChange,
    NameConflictError,
    ResetKeep,
    StoreChoice,
    StoreChoiceRequiredError,
    StoreInUseError,
    StoreRef,
    SubAgentLimitError,
    VersionConflictError,
    VersionNotFoundError,
)
from hagent_app.agents.runtime import RUNTIME_KEY, AgentRuntime
from hagent_app.harness.descriptor import DESCRIPTORS, Feature, has
from hagent_app.json_schema import SchemaRefusedError, safe_validator
from hagent_app.storage import transaction

_AGENT_SELECT = """
SELECT a.id, a.name, a.enabled, a.current_version, a.created_at, a.updated_at,
       a.parent_agent_id, a.code_commit_at, a.code_commit_sha,
       v.definition, s.id AS store_id, s.name AS store_name,
       d.data AS declarations
FROM agents a
JOIN agent_versions v ON v.agent_id = a.id AND v.version = a.current_version
LEFT JOIN knowledge_stores s ON s.owner_agent_id = a.id AND s.private = 1
LEFT JOIN code_declarations d ON d.agent_id = a.id
"""


def _kind_filter() -> tuple[str, list[str]]:
    """The SQL condition and its arguments that keep the agents of a
    registered harness (TASK-255.3). A stored agent of a removed kind (the
    pipeline) stays in the database, but no read returns it, so it cannot
    stop the app start or the agent list. ``unsupported_agents`` lists it."""
    kinds = list(DESCRIPTORS.kinds())
    return f"a.kind IN ({', '.join('?' * len(kinds))})", kinds


_VERSION_SELECT = """
SELECT agent_id, version, definition, change, source_agent_id, source_version,
       created_at, note, request_id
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


def _runtime(definition: AgentDefinition, data: str | None) -> AgentRuntime | None:
    """The runtime settings of the last valid ``agent.toml`` (TASK-82.2),
    for an agent with declarations. ``None`` for another agent."""
    if not has(definition, Feature.DECLARATIONS):
        return None
    try:
        stored = json.loads(data) if data is not None else {}
    except ValueError:
        stored = {}
    found = stored.get(RUNTIME_KEY) if isinstance(stored, dict) else None
    return AgentRuntime.from_data(found)


def _agent(row: sqlite3.Row) -> Agent:
    definition = AgentDefinition.from_json(row["definition"])
    store = (
        StoreRef(row["store_id"], row["store_name"])
        if row["store_id"] is not None
        else None
    )
    return Agent(
        id=row["id"],
        name=row["name"],
        enabled=bool(row["enabled"]),
        version=row["current_version"],
        definition=definition,
        private_store=store,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        parent_agent_id=row["parent_agent_id"],
        code_commit_at=row["code_commit_at"],
        code_commit_sha=row["code_commit_sha"],
        runtime=_runtime(definition, row["declarations"]),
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
    own_store_id: str | None,
) -> None:
    """Raise ``DefinitionInvalidError`` if the core passes an ancestor's."""
    parent = get_agent(conn, parent_id)
    chain = [parent, *ancestors(conn, parent_id)]
    errors = ancestor_errors(chain, definition, own_store_id)
    if errors:
        msg = "the sub-agent core passes the core of its parent"
        raise DefinitionInvalidError(msg, errors)


# ---------------------------------------------------------------- writes


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug[:40] or "agent"


def _store_name(conn: sqlite3.Connection, agent_name: str, kind: str) -> str:
    """A free store name in the agent type ``kind``."""
    base = f"{_slug(agent_name)}_private"
    name, n = base, 1
    while conn.execute(
        "SELECT 1 FROM knowledge_stores WHERE agent_kind = ? "
        "AND name = ? COLLATE NOCASE",
        (kind, name),
    ).fetchone():
        n += 1
        name = f"{base}_{n}"
    return name


def _marked(row: sqlite3.Row) -> bool:
    """Whether a store row is marked as deleted (TASK-221). The tests of
    earlier migrations create agents on a table with no ``deleted_at``."""
    # sqlite3.Row: "in" tests the values, keys() the column names.
    return "deleted_at" in row.keys() and row["deleted_at"] is not None  # noqa: SIM118


def store_fits(store_kind: str | None, agent_kind: str) -> bool:
    """Whether an agent of the type ``agent_kind`` can use a store of the
    type ``store_kind`` (TASK-231.6).

    This is the only rule for it. ``_check_stores`` applies it at each
    definition write, and ``knowledge/type_stores.py`` at each call of an
    agent. A store with no type fits no agent.
    """
    return store_kind is not None and store_kind == agent_kind


def _check_stores(
    conn: sqlite3.Connection,
    definition: AgentDefinition,
    private_store_id: str | None,
) -> None:
    """Check the knowledge attachments against the store table.

    ``private_store_id`` is ``None`` for an agent with no private store (a
    code agent, design-code-first section 18): the private-store rules
    then do not apply.
    """
    errors: list[dict[str, Any]] = []
    if definition.knowledge and not has(definition, Feature.KNOWLEDGE_STORES):
        errors.append(
            {
                "loc": ["knowledge"],
                "msg": f"a {definition.kind} agent has no knowledge stores",
                "type": "stores_not_supported",
            }
        )
        msg = "the agent definition is not valid"
        raise DefinitionInvalidError(msg, errors)
    for i, attachment in enumerate(definition.knowledge):
        row = conn.execute(
            "SELECT * FROM knowledge_stores WHERE id = ?", (attachment.store_id,)
        ).fetchone()
        if row is None or _marked(row):
            errors.append(
                {
                    "loc": ["knowledge", i, "store_id"],
                    "msg": f"no knowledge store with ID {attachment.store_id!r}",
                    "type": "store_not_found",
                }
            )
        elif not store_fits(row["agent_kind"], definition.kind):
            errors.append(
                {
                    "loc": ["knowledge", i, "store_id"],
                    "msg": (
                        f"the store {row['name']!r} is not a store of "
                        f"{definition.kind} agents"
                    ),
                    "type": "store_type",
                }
            )
        elif row["builtin"] and attachment.access != "read":
            errors.append(
                {
                    "loc": ["knowledge", i, "access"],
                    "msg": "a built-in store takes read access only",
                    "type": "builtin_store_access",
                }
            )
        elif (
            private_store_id is not None
            and attachment.store_id == private_store_id
            and (attachment.access != "read_write")
        ):
            errors.append(
                {
                    "loc": ["knowledge", i, "access"],
                    "msg": "the private store needs read_write access",
                    "type": "private_store_access",
                }
            )
    if private_store_id is not None and not any(
        a.store_id == private_store_id for a in definition.knowledge
    ):
        errors.append(
            {
                "loc": ["knowledge"],
                "msg": f"the private store {private_store_id!r} must stay attached",
                "type": "private_store_missing",
            }
        )
    if errors:
        msg = "the agent definition is not valid"
        raise DefinitionInvalidError(msg, errors)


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
    """Raise ``DefinitionInvalidError`` if ``definition`` changes the kind.

    A conversion is not in the first version (design-code-first section 17).
    """
    if definition.kind != current.definition.kind:
        msg = "the kind of an agent cannot change"
        raise DefinitionInvalidError(
            msg, [{"loc": ["kind"], "msg": msg, "type": "kind_fixed"}]
        )


def check_draft(
    conn: sqlite3.Connection, agent_id: str, definition: AgentDefinition
) -> Agent:
    """Check a draft definition of a live agent as an edit would, without
    a write. Return the agent. Raise ``AgentNotFoundError`` or
    ``DefinitionInvalidError``."""
    current = get_agent(conn, agent_id)
    # A test invocation of a draft must not run a code agent as a pipeline
    # agent (task-66.2).
    _check_kind(current, definition)
    _check_stores(
        conn, definition, current.private_store.id if current.private_store else None
    )
    _check_peers(conn, agent_id, definition)
    if current.parent_agent_id is not None:
        _check_bounds(
            conn,
            current.parent_agent_id,
            definition,
            current.private_store.id if current.private_store else None,
        )
    return current


def _with_private_store(
    definition: AgentDefinition, store_id: str, replace: str | None = None
) -> AgentDefinition:
    """Attach the private store, or move the attachment from ``replace``."""
    attachments = list(definition.knowledge)
    for i, attachment in enumerate(attachments):
        if attachment.store_id in {store_id, replace}:
            attachments[i] = attachment.model_copy(update={"store_id": store_id})
            break
    else:
        attachments.insert(
            0,
            KnowledgeAttachment(
                store_id=store_id, access="read_write", inject_main=True
            ),
        )
    # Validate again, so that the cross-field rules see the new list.
    data = definition.to_data()
    data["knowledge"] = [a.model_dump(mode="json") for a in attachments]
    return AgentDefinition.model_validate(data, strict=False, by_alias=True)


def _without_store(definition: AgentDefinition, store_id: str) -> AgentDefinition:
    """The definition without its attachment of ``store_id``."""
    data = definition.to_data()
    data["knowledge"] = [
        a.model_dump(mode="json")
        for a in definition.knowledge
        if a.store_id != store_id
    ]
    return AgentDefinition.model_validate(data, strict=False, by_alias=True)


def _insert_version(  # noqa: PLR0913, PLR0917 - one argument per column
    conn: sqlite3.Connection,
    agent_id: str,
    version: int,
    definition: AgentDefinition,
    change: Change,
    now: str,
    source: tuple[str, int] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO agent_versions (agent_id, version, definition, change, "
        "source_agent_id, source_version, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            agent_id,
            version,
            definition.to_json(),
            change,
            source[0] if source else None,
            source[1] if source else None,
            now,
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
    replace_store: str | None = None,
    parent_agent_id: str | None = None,
    also: Callable[[sqlite3.Connection, str], None] | None = None,
) -> Agent:
    """Create an agent, its private store and version 1.

    ``also`` writes the rows of a caller in the same transaction, with the
    ID of the new agent: the template of a machine agent (TASK-210.30). Its
    error rolls the create back.

    A code agent gets no private store: ``knowledge/`` in its tree replaces
    it (design-code-first section 18). ``replace_store`` (the private store
    of a copied agent) then goes from its attachments, so that the copy does
    not attach the private store of the source.

    ``parent_agent_id`` makes a sub-agent of that live agent (task-51.5).
    The core must stay inside the core of each ancestor
    (``agents/bounds.py``), else ``DefinitionInvalidError``.
    """
    agent_id, now = _new_id(), _now()
    store_id: str | None = _new_id() if has(definition, Feature.PRIVATE_STORE) else None
    _check_result_schema(definition)
    if parent_agent_id is not None and not has(definition, Feature.SUB_AGENT):
        # Design-code-first section 18: no sub-agents for code agents.
        msg = "a sub-agent cannot be a code agent"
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
                "VALUES (?, ?, 1, 1, ?, ?, ?)",
                (agent_id, definition.name, now, now, parent_agent_id),
            )
        except sqlite3.IntegrityError as err:
            raise _name_conflict(definition.name) from err
        if store_id is not None:
            conn.execute(
                "INSERT INTO knowledge_stores (id, name, description, "
                "owner_agent_id, private, created_at, agent_kind) "
                "VALUES (?, ?, ?, ?, 1, ?, ?)",
                (
                    store_id,
                    _store_name(conn, definition.name, definition.kind),
                    f"Private notes of the agent {definition.name}.",
                    agent_id,
                    now,
                    definition.kind,
                ),
            )
            definition = _with_private_store(definition, store_id, replace_store)
        elif replace_store is not None:
            definition = _without_store(definition, replace_store)
        _check_stores(conn, definition, store_id)
        _check_peers(conn, agent_id, definition)
        if parent_agent_id is not None:
            _check_bounds(conn, parent_agent_id, definition, store_id)
        _insert_version(conn, agent_id, 1, definition, change, now, source)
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
    _check_stores(
        conn,
        definition,
        current.private_store.id if current.private_store else None,
    )
    _check_peers(conn, agent_id, definition)
    if current.parent_agent_id is not None:
        # Every write path of a sub-agent core passes here: the API, the
        # manage tools, restore, reset and the sub-agent tools.
        _check_bounds(
            conn,
            current.parent_agent_id,
            definition,
            current.private_store.id if current.private_store else None,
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
    _insert_version(conn, agent_id, version, definition, change, now, source)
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
) -> tuple[Agent, bool]:
    """Add a new version with the content of an earlier version.

    The stored definition is validated again, because the rules or the
    store table can have changed since the version was written.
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
    )


def reset_target(
    conn: sqlite3.Connection,
    agent_id: str,
    defaults: dict[str, Any],
    keep: ResetKeep,
) -> tuple[Agent, AgentDefinition]:
    """The live agent and the definition that "Reset to default" saves.

    The target is ``defaults`` (the new-agent defaults) with the name and
    the knowledge attachments of the agent when ``keep`` says so. The
    private store always stays attached.
    """
    agent = get_agent(conn, agent_id)
    data = json.loads(json.dumps(defaults))
    # The kind is fixed (design-code-first section 17).
    data["kind"] = agent.definition.kind
    if keep.name:
        data["name"] = agent.name
    data["knowledge"] = (
        [a.model_dump(mode="json") for a in agent.definition.knowledge]
        if keep.knowledge
        else []
    )
    try:
        target = AgentDefinition.model_validate(data, strict=False, by_alias=True)
    except ValidationError as err:
        msg = "the agent definition is not valid"
        raise DefinitionInvalidError(msg, validation_details(err)) from err
    if agent.private_store is not None:
        target = _with_private_store(target, agent.private_store.id)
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


def copy_agent(
    conn: sqlite3.Connection,
    agent_id: str,
    name: str | None,
    *,
    base_version: int | None = None,
) -> Agent:
    """Create a new agent from the current definition of another agent.

    The copy of a pipeline agent gets its own private store. The copy of a
    code agent gets none. Shared attachments stay. The copy has no remote
    (TASK-66.11.1): one remote holds the repository of one agent, and two
    agents that push ``main`` to one remote refuse each other. The copy of a
    machine agent has no ``machine.repos`` for the same reason (TASK-241.7). With
    ``base_version``, the source must be at that version: the copy then
    holds exactly that definition. The copy of a sub-agent is a sub-agent
    of the same parent, so it stays under the same guardrails.
    """
    source = get_agent(conn, agent_id)
    _check_base(source, base_version)
    data = source.definition.to_data()
    data["name"] = name if name is not None else _copy_name(conn, source.name)
    data.pop("remote", None)
    # The same for the remotes of the mirrors of a machine (TASK-241.7).
    machine = data.get("machine")
    if isinstance(machine, dict):
        machine.pop("repos", None)
    try:
        definition = AgentDefinition.model_validate(data, strict=False, by_alias=True)
    except ValidationError as err:
        msg = "the agent definition is not valid"
        raise DefinitionInvalidError(msg, validation_details(err)) from err
    return create_agent(
        conn,
        definition,
        change="copy",
        source=(source.id, source.version),
        replace_store=source.private_store.id if source.private_store else None,
        parent_agent_id=source.parent_agent_id,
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


def record_code_commit(
    conn: sqlite3.Connection, agent_id: str, sha: str, at: str | None = None
) -> None:
    """Record a commit by the agent to its repository (TASK-85).

    Only ``agent_git.commit`` calls it. A commit of the app or of the
    operator does not. This adds no definition version and does not move
    ``updated_at``.
    """
    with transaction(conn):
        conn.execute(
            "UPDATE agents SET code_commit_at = ?, code_commit_sha = ? WHERE id = ?",
            (at or _now(), sha, agent_id),
        )


def mark_store_deleted(conn: sqlite3.Connection, store_id: str, now: str) -> None:
    """Mark a knowledge store as deleted (TASK-221). The caller holds the
    write transaction.

    No reader of the app sees a marked store. The background prune
    (``knowledge/prune.py``) removes its rows in batches. The new name
    ``deleted:<id>`` frees the old name. A store name cannot hold ``:``, so
    no other store has the new name. The store loses its private owner, so
    that the private-owner index and its check stay correct."""
    conn.execute(
        "UPDATE knowledge_stores SET deleted_at = ?, name = 'deleted:' || id, "
        "private = 0, owner_agent_id = NULL, updated_at = ? WHERE id = ?",
        (now, now, store_id),
    )


def delete_agent(
    conn: sqlite3.Connection,
    agent_id: str,
    private_store: StoreChoice | None,
    *,
    base_version: int | None = None,
) -> list[str]:
    """Delete an agent. Keep or delete its private store, as the user chose.

    The agent row and its versions stay for history, marked as deleted.
    The live sub-agents below the agent go too (task-51.5), and their
    private stores get the same choice. Return the IDs of every deleted
    agent, the agent first.
    """
    if private_store not in {"keep", "delete"}:
        msg = "say whether to keep or delete the private store: keep or delete"
        raise StoreChoiceRequiredError(msg, {"choices": ["keep", "delete"]})
    with transaction(conn):
        agent = get_agent(conn, agent_id)
        _check_base(agent, base_version)
        doomed = [agent] + [
            a
            for a in (find_agent(conn, d) for d in descendant_ids(conn, agent_id))
            if a is not None
        ]
        doomed_ids = {a.id for a in doomed}
        for one in doomed:
            _delete_one(conn, one, private_store, doomed_ids)
    return [a.id for a in doomed]


def _delete_one(
    conn: sqlite3.Connection,
    agent: Agent,
    private_store: StoreChoice,
    doomed_ids: set[str],
) -> None:
    store = agent.private_store
    if store is not None and private_store == "delete":
        users = [
            a.id
            for a in list_agents(conn)
            if a.id not in doomed_ids
            and any(k.store_id == store.id for k in a.definition.knowledge)
        ]
        if users:
            msg = "other agents attach the private store"
            raise StoreInUseError(msg, {"agent_ids": users})
        # The mark hides the store at once. The background prune removes its
        # rows in batches (TASK-221, knowledge/prune.py).
        mark_store_deleted(conn, store.id, _now())
    elif store is not None:
        conn.execute(
            "UPDATE knowledge_stores SET private = 0, owner_agent_id = NULL "
            "WHERE id = ?",
            (store.id,),
        )
    now = _now()
    conn.execute(
        "UPDATE agents SET enabled = 0, deleted_at = ?, updated_at = ? WHERE id = ?",
        (now, now, agent.id),
    )
    # Shadow runs hold rule and turn results: they go with the agent
    # (task-42 review M1).
    conn.execute("DELETE FROM rule_shadow_runs WHERE agent_id = ?", (agent.id,))
    # Managed outputs (task-64) belong to the agent: the integration removes
    # the agent device, and so their entities.
    conn.execute("DELETE FROM managed_outputs WHERE agent_id = ?", (agent.id,))
    # Their devices (TASK-137) go with them.
    conn.execute("DELETE FROM managed_devices WHERE agent_id = ?", (agent.id,))
    # Their write history (TASK-111) goes with them, in the background prune
    # of the pipeline rows (TASK-219, pipeline/retention.py): one agent can
    # have many writes.
    # The values of declared inputs (TASK-83) go with the agent too.
    conn.execute("DELETE FROM code_input_values WHERE agent_id = ?", (agent.id,))
    # The pending wake and the fix attempts of a code agent (TASK-66.16): the
    # waker must not see the agent again. The background prune deletes the
    # larger tables of the agent (code/retention.py).
    conn.execute("DELETE FROM code_wakes WHERE agent_id = ?", (agent.id,))
    conn.execute("DELETE FROM code_fingerprints WHERE agent_id = ?", (agent.id,))
    # The ports and the sandbox origin of a machine agent (TASK-210.5): the
    # machine goes with the agent. The pipeline retention deletes its runs
    # (pipeline/retention.py).
    conn.execute("DELETE FROM machine_ports WHERE agent_id = ?", (agent.id,))
    conn.execute("DELETE FROM machine_origins WHERE agent_id = ?", (agent.id,))
    # The webhook decisions of the operator (TASK-210.6). The pipeline
    # retention deletes the call records.
    conn.execute("DELETE FROM machine_port_optins WHERE agent_id = ?", (agent.id,))
    # The version records and the backup exclusions (TASK-210.7): the
    # snapshots go with the machine.
    conn.execute("DELETE FROM machine_versions WHERE agent_id = ?", (agent.id,))
    conn.execute("DELETE FROM machine_backup WHERE agent_id = ?", (agent.id,))
    # The registered repositories (TASK-241.7). The machine component
    # deletes their mirrors.
    conn.execute("DELETE FROM machine_repos WHERE agent_id = ?", (agent.id,))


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
