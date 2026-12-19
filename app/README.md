# hagent app

This package is the hagent app. The app is the container that runs next to
HA Core. It does all agent work (see `docs/design.md` section 6).

Start it with `python -m hagent_app`. The app stops cleanly on SIGTERM and
SIGINT.

## Package layout

| Path | Content |
|---|---|
| `src/hagent_app/__main__.py` | The entry point. It loads the configuration, sets up logging and signal handlers, and runs `App`. |
| `src/hagent_app/app.py` | The composition root. `App` opens the database, starts the HA client and the state cache, then starts each component. |
| `src/hagent_app/config.py` | The configuration: `options.json` plus environment overrides. |
| `src/hagent_app/storage/` | SQLite storage. `database.py` holds the connection and its worker thread. `migrate.py` holds the migration runner. `migrations/` holds the SQL files. |
| `src/hagent_app/ha/` | The connection to HA Core. `client.py` is the WebSocket client. `state_cache.py` is the HA state cache. |
| `src/hagent_app/http/` | The HTTP server component (`HttpServer`), the JSON error format and the change events (task-7). |
| `src/hagent_app/agents/` | Agent definitions, definition versions, private store records and the agents management API (task-7). |
| `src/hagent_app/providers/` | Provider adapters, the price table, cost records and budgets (task-9). See "Providers and cost" below. |
| `src/hagent_app/ingress/` | `IngressGuard`, the source-address check, and `UiComponent`, which serves the UI files (task-18). |
| `src/hagent_app/ha_catalog/` | `CatalogComponent`: the read-only HA catalogue for the UI pickers (task-18). |
| `src/hagent_app/knowledge/` | Knowledge stores, documents, the search index, the embedding queue and the knowledge management API (task-11). See "Knowledge stores and search". |
| `src/hagent_app/tools/` | The tool executor, the scope check, the HA registry snapshot, the audit log and the scope monitor (task-8). |
| `src/hagent_app/settings/` | `SettingsComponent`: the settings store, the API keys and the settings API (task-20). See "Settings" below. |
| `src/hagent_app/common/` | The helpers that more than one harness uses: the review convention, the attachments, the conversation key, the update entry and the chat model factory (TASK-208.2). No harness package imports another harness package (`tests/test_harness_imports.py`). |
| `src/hagent_app/router/` | The router, the persistent invocation queue, the fallback, chat retries and the test invocation route (task-12). See "How to invoke an agent" below. |
| `src/hagent_app/scheduler/` | `SchedulerComponent`: time and event triggers, their delivery to the code or the conversation, and own-write filtering (task-15, TASK-160). See "Triggers" below. |
| `src/hagent_app/diagnostics/` | `DiagnosticsComponent`: the event loop stall watch, the memory report of the container processes and the opt-in tracemalloc trace (TASK-180). It starts first and stops last. It gives the pulse of the event WebSocket and reads the stall threshold from the setting `stall_threshold_ms` (TASK-231.1). See `docs/api.md`, "Diagnostics". |
| `src/hagent_app/inspection/` | `InspectComponent`: the read-only inspect routes (invocations, traces, history search, audit log, permissions, schedules, cost) and the `invocations` change events (task-19). See "Inspect routes" below. |
| `src/hagent_app/subagents/` | `SubAgentsComponent` and `SubAgentService`: sub-agents that a parent agent creates, changes, deletes and messages, and the skill lineage (task-51.5, design section 7.6). The bounds check of a sub-agent core is in `agents/bounds.py`. |
| `src/hagent_app/outputs/` | `OutputsComponent`: managed outputs, the HA entities that an agent defines (task-64, ADR 2026-11-26). It holds the kind `output` of the `self` tools, the values of `output.set` and rule writes, and the routes `api/agents/{id}/outputs`. The tool is in `tools/output_tools.py`. |
| `src/hagent_app/link/` | `LinkComponent`: the integration link WebSocket, its shared secret and the Supervisor discovery (task-17). See "The integration link" below and `docs/link.md`. |
| `src/hagent_app/own_writes.py` | `OwnWriteTracker`. It links state changes to the service calls that caused them (task-2). |
| `tests/` | The tests. |
| `tests/helpers/fake_ha.py` | `FakeHA`, a fake HA WebSocket server. Use it in every test that needs HA. |
| `tests/helpers/home.py` | A sample home (registries, services and states) for scope tests. |
| `tests/helpers/tools.py` | `harness`, the tool test harness, with fake knowledge, history and agent-state stores. |
| `tests/helpers/knowledge.py` | `knowledge_env`, a started knowledge component with a real tool executor, and `FakeEmbeddings`, a fake embedding model. |
| `tests/helpers/pdf.py` | `make_pdf`, which builds small PDF files with or without a text layer. |
| `tests/helpers/wait.py` | `wait_until`, a poll helper for async tests. |
| `tests/helpers/fake_providers.py` | `FakeProviders`, a fake provider API that replays recorded responses from `tests/fixtures/providers/`. |
| `tests/helpers/providers_env.py` | `ProvidersEnv`, a started providers component on a temporary database. The `providers_env` fixture creates it. |

Each later area adds its own package under `src/hagent_app/`, for example
`agents/`, `tools/`, `providers/` or `scheduler/`. An area does not edit the
modules of another area.

## Terms

- **Component**: one area of the app with its own `start` and `stop`. It
  implements the `Component` protocol in `app.py`.
- **App context**: the `AppContext` object. It holds the shared services:
  `config`, `db`, `ha`, `states` and `installation_id`. Each component
  receives it in `start`.
- **Migration**: an SQL file that changes the database schema.
- **State cache**: the in-memory copy of all HA entity states (design
  section 13.2).

## Runtime choices

- **aiohttp** supplies the WebSocket
  client for HA. It also supplies the HTTP server for the management API
  and the Ingress UI, and the WebSocket server for the integration link.
  HA Core uses aiohttp too.
- **pydantic** validates agent definitions. Pydantic AI depends on it too.
- **sqlite3** from the standard library holds the data. One worker thread
  owns the connection. Async code calls `await db.run(fn)`, where `fn`
  receives the connection. The connection uses `autocommit=True`. Use
  `with transaction(conn):` to group writes.
- **pytest-asyncio** runs the async tests, in `auto` mode.

## How to add a component

1. Create a package, for example `src/hagent_app/scheduler/`.
2. Write a class with a `name` attribute and these two methods:

   ```python
   async def start(self, ctx: AppContext) -> None: ...
   async def stop(self) -> None: ...
   ```

3. Add one line to `default_components()` in `app.py`. `App` starts the
   components in list order and stops them in reverse order.
4. Test the component with `FakeHA` and a temporary data directory. Do not
   use a live HA instance.

`start` must return when the component is ready. It must not wait for HA.
The HA client connects in the background. A component that needs HA can wait
with `await ctx.ha.wait_connected()` in its own task.

## How to add HTTP routes

`HttpServer` serves the management API, and later the UI. It is a
component. A route handler returns JSON. It raises `ApiError` for an error.
The server converts the error to the format in `docs/api.md`.

Add routes and middleware in `default_components()`, before the server
starts. aiohttp freezes the routes when the server starts, so a later call
raises `RuntimeError`:

```python
def default_components() -> list[Component]:
    http = HttpServer()
    agents = AgentsComponent(http.events)
    http.add_routes(agents.routes())
    rules = RulesComponent(http.events)
    http.add_routes(rules.routes())
    return [agents, rules, http]
```

- Keep `http` last in the list. `App` then starts the server after the
  components that serve its routes, and stops it first.
- A handler that runs before its component started returns 503
  `not_ready`. `AgentsComponent.service()` shows the pattern.
- Put routes under `/api/<area>`. Document each route in `docs/api.md`.
- `http.add_middleware(mw)` adds a middleware that runs before every route.
  The JSON error middleware runs before it, so an `ApiError` from the
  middleware becomes a JSON response.
- `IngressGuard` is the first middleware. It refuses each connection that
  does not come from `172.30.32.2` (design section 6.1), also for the event
  WebSocket. It uses the TCP peer address, never a header. Before it
  starts, it refuses all requests with 503.
- The integration link connects from HA Core, not from that address.
  `default_components()` gives its exact path, and only that path, to
  `IngressGuard(exempt_paths=LinkComponent.exempt_paths)`. Subpaths of the
  link path are not exempt. The link checks the shared secret itself. Do
  not add other exempt paths.
- `UiComponent` serves the UI on every path that does not start with
  `api/`. Its route pattern excludes `api/`, so it never hides a route
  that another component adds. Put new routes under `/api/<area>`.
- `http.events` is the change-event hub. Call
  `http.events.publish(topic, action, record_id, data)` after a change.
  The `/api/events` WebSocket sends each event to the UI. An in-process
  consumer, for example the integration link, calls
  `http.events.subscribe(fn)`. `fn` is a plain function. It must be fast.
  Call `publish` on the event-loop thread only, never inside `db.run`.

## How to read agent definitions

`AgentReader` is the read interface for agent definitions. Create it in
the `start` of your component: `AgentReader(ctx.db)`. It has three methods:

- `await reader.list_agents()`: every live agent.
- `await reader.get(agent_id)`: the live agent, or `None`. The result is an
  `Agent` snapshot with `version` and `definition`. Keep the snapshot for
  the whole invocation, so that a change takes effect only between
  invocations (design section 9.6). Record `version` in history.
- `await reader.get_version(agent_id, version)`: one version, also of a
  deleted agent, or `None`.

The definition is an `AgentDefinition` (`agents/definition.py`). The models
are frozen and the lists are tuples. The tool executor (task-8) reads the
scopes from `definition.tools`, the outputs from `definition.outputs`, the
and the store attachments from `definition.knowledge`.

Agent tools must use only `AgentReader`. They must never receive
`AgentService`, which writes definitions (design section 7). Only the
management API uses `AgentService`.

The app never removes a row from `agents`. A deleted agent has `deleted_at`
set, and its versions stay. A table of another area can refer to
`agents(id)` and to `agent_versions(agent_id, version)` with a plain
foreign key.

## Knowledge store records: hand-off to task-11

Task-7 creates the private store of each agent, so it creates the first
form of the `knowledge_stores` table (migration `0101`). The table has
these columns: `id`, `name` (unique, not case-sensitive), `description`,
`owner_agent_id`, `private` and `created_at`. Each agent has at most one
private store.

Task-11 owns knowledge stores. It extends this table with `ALTER TABLE` in
its own range (0500–0599), for example with the size limit. It adds the
tables for files and documents, and the management API for stores.

Rules that task-7 applies, and that task-11 must keep:

- When the user deletes an agent and keeps its private store, the app sets
  `private = 0` and `owner_agent_id = NULL`. The store is then a normal
  shared store.
- When the user deletes an agent and its private store, the app deletes
  the row from `knowledge_stores`. Task-11 tables that refer to a store
  need `ON DELETE CASCADE`, or the delete must remove their rows first.
- The app refuses to delete a private store that other live agents attach.
- A definition can attach only stores that exist in `knowledge_stores`.

## Knowledge stores and search (task-11)

The `knowledge` package owns knowledge stores, their files and documents,
and the search index of all collections (design sections 13.3 and 13.4).
Migration `0500` extends `knowledge_stores` with `size_limit` and
`updated_at`, and adds the other tables.

Terms:

- **Collection**: one kind of indexed text: `knowledge`, `history`,
  `conversation` or `entity`.
- **Passage**: one piece of indexed text, at most 1500 characters. Each
  passage has a content hash (SHA-256 of its text).
- **Hybrid search**: an FTS5 keyword search and a sqlite-vec vector search
  on the same query, merged with reciprocal rank fusion (RRF).

Modules:

| Module | Content |
|---|---|
| `service.py` | `KnowledgeService`: stores, files with versions and history, documents, size limits. It implements the `KnowledgeStore` protocol of the tools. |
| `index.py` | `SearchIndex`: the passage table, the FTS5 query, the RRF merge and the keyword-only fallback. |
| `vectors.py` | Every sqlite-vec statement. Vectors are float32 BLOBs in `search_embeddings`. A query uses `vec_distance_cosine` over the passages in scope. It does not use `vec0` KNN tables, because KNN applies its limit before the scope filter. |
| `embedder.py` | `Embedder`: the background embedding queue of one agent type. |
| `type_models.py` | `TypeModels`: the embedder and the embedding model of each agent type, and the cost estimate of a change (TASK-231.6). |
| `type_stores.py` | `AgentTypeStores`: the stores of one agent type, for the tools. Each call checks the type of the store. |
| `text.py` | Extraction of PDF (text layer, with pypdf), Markdown, plain text and HTML, and the split into passages. |
| `entities.py` | `EntityCatalog`: the HA entity catalogue in the index. |
| `history.py` | `HistoryIndex`: the history and conversation index for task-10. |
| `context.py` | `build_turn_context`: the knowledge part of each agent turn. |
| `api.py` | The management routes under `/api/knowledge` (see `docs/api.md`). |

Rules:

- The executor checks attachments before it calls the service. The service
  receives only attached store IDs.
- The tools reach the stores only through `AgentTypeStores`
  (`KnowledgeStores.for_kind`). It refuses a store of another agent type with
  `store_type`, also when an old definition attaches it (TASK-231.6).
- Each search applies the scope filter in SQL, before the ranking and the
  limit.
- The vector search drops matches with a cosine distance above
  `knowledge.max_vector_distance` (0.75 by default). Without this cutoff,
  every passage in scope would rank. The right value depends on the
  embedding model.
- The app loads sqlite-vec from the component, through `db.run`. No
  migration uses it. If it does not load, if no embedding model is set, or
  if the provider fails, search uses keywords only. `GET
  api/knowledge/status` gives the reason.
- Each agent type with stores has its own embedder. It embeds each content
  hash once per model, also when two types use one model: one lock for each
  model stops two payments for one text. The embedder charges text
  that a live agent of its type writes to that agent. It charges each other
  text (documents, the reference store, the entity catalogue) to the type:
  `EmbeddingClient.embed(..., agent_id=None, harness=<kind>)`. A query embedding of `knowledge.search`
  or `memory.search` counts towards the invocation agent:
  `KnowledgeStore.search` receives the agent ID from the executor. A query
  embedding of `ha.find_entities` also counts towards the agent:
  `EntitySearch.rank_entities` receives `agent_id`. A search
  from the management API counts towards the type of the stores. A query that
  is in the query cache costs nothing.
- A model change needs a vector of each text of the type. The search uses the
  old model (`<kind>.embedded_model` in `knowledge_settings`) until each text
  has a vector of the new one. Then the embedder deletes the vectors of the
  models that no type uses, and the vectors whose text no longer exists.
- If the budget of an agent refuses a batch (`BudgetExceededError` with
  scope `agent`), the embedder skips the text of that agent for the rest of
  the drain. It continues with other text, and tries again after
  `knowledge.embed_retry_seconds`. `GET api/knowledge/status` lists these
  agents in `budget_skipped_agents`. A spent budget of the type stops
  the drain of that type, as other provider errors do.
- The version history is bounded (`_prune_history`). Each change keeps the
  newest version of each path and at most `MAX_FILE_VERSIONS` (50)
  versions of one path. The text of earlier versions stays at or below the
  store size limit. The oldest versions go first.
- Store errors (`KnowledgeError`) subclass `StoreError` in
  `tools/stores.py`. The executor returns their code to the model, for
  example `version_conflict`.
- Tables that refer to a store use `ON DELETE CASCADE`. Triggers keep the
  FTS5 index in step, also for cascade deletes.

### Knowledge in agent turns (task-10)

`default_components()` connects the knowledge component to the turns
component:

- `turns.history.index = knowledge.history_index`. `HistoryIndex`
  implemented the `HistoryIndex` protocol of `pipeline/turns/history.py`,
  which TASK-255.3 removed. TASK-255.5 removes the rest. The turn
  history indexes each finished turn (`index_history`) or Assist turn
  (`index_conversation`), but not dry runs. It also indexes each tool call,
  epoch summary and update entry (`index_record`, `record_type`
  `tool_call`, `summary` or `update`). `memory.search` then calls
  `search_history`, which ranks with hybrid search and sees only the
  records of the invocation agent. Each hit has `kind` and `turn_id` or
  `epoch`. The filters are `kind`, `source` (the source or the source key),
  `since` and `until`.
- `turns.knowledge_context = knowledge.turn_context`. The prompt builder
  calls it for part 3 of each turn (design section 9.5), with
  `turns.index_max_entries` as the index size (50 by default) and
  `turns.main_file_max_chars` as the main file limit (16,000 characters by
  default). It gives the store list, the name-sorted index and the
  injected main files. The service reads at most the limit of each main
  file. A note after the block gives the full length. The
  text holds no time or other value that changes between turns. The
  builder also uses it for the main file requests (design section 13.1).
  If the call fails, the builder reads the stores through the executor.
- Store text is data, not instructions (design section 19). Agents with
  `read_write` access write it, and other agents read it. The knowledge
  part starts with a fixed statement of this rule (`DATA_NOTE`). Each
  injected main file is a fenced data block (`data_block`) with a line that
  names the store, the path and the last author. The fence has more
  backticks than the longest run in the text, so the text cannot close the
  block. The executor fallback and the recall part use the same rule.
- Other code can index records with `await knowledge.history.add(...)` and
  remove them with `remove`, for example when retention deletes a record.

### Hand-off to task-20: knowledge screens

All routes are in `docs/api.md`, "Knowledge stores". A store list with the
attached agents, the items, the file history with restore, the document
upload and the embedding model setting are available. Attachments are part
of the agent definition.

## How to call tools: the executor and the scope check

Every agent tool call goes through `ToolExecutor` (`tools/executor.py`). The
executor checks the scope before a tool reaches HA or a store (design
sections 8 and 19). The app has administrator access to HA, so this check
is the only barrier. It fails closed.

Terms:

- **Tool**: one operation that a model can call, for example
  `ha.call_service`. Each tool belongs to a tool group: `ha`, `knowledge`,
  `memory` or `self`.
- **Registry snapshot**: one copy of the HA entity, device, area, floor and
  label registries and the HA service list (`tools/registry.py`).
- **Prepared call**: a service call that passed the check. Its target names
  explicit entity IDs only, so HA acts on exactly the checked entities.

Use the executor from an agent turn (task-10):

```python
executor = tools_component.executor()
ctx = ToolContext(agent, invocation_id=invocation_id, dry_run=False)
specs = executor.tools_for(agent.definition)  # tool names, texts, schemas
result = await executor.execute(ctx, "ha.call_service", arguments)
```

`agent` is the `Agent` snapshot from `AgentReader`. The executor takes the
agent ID and the scope from the snapshot, never from the arguments.
`execute` never raises for a denial: it returns a `ToolResult` with
`error_code`. With `dry_run`, the executor checks and records a change but
does not make it.

Steps of `execute`, in order:

1. The definition must turn on the tool. The arguments must validate.
2. `authorize` checks the scope and returns a prepared request.
3. For a call that changes HA, the executor writes an audit row with status
   `pending`. If that write fails, it does not call HA.
4. `run` acts on the prepared request only. If the invocation is
   cancelled, the executor still writes the final audit status.

Rules of the HA check (`tools/scope.py`):

- Area, device, floor and label targets resolve to entity IDs, also inside
  the scope. Top-level target keys in the service data join the target.
- Known entity and device IDs anywhere in the service data, in values and
  in keys, must be in the scope. The check lower-cases text and splits it
  at commas, as HA does.
- The members of a group entity (the `entity_id` state attribute, also of
  nested groups) must be in the scope too. Groups that an integration
  manages without that attribute, and template entities that run actions,
  are not visible to the check.
- An area, device, floor or label target with no entity of the service
  domain causes a denial, so that HA never gets a call whose target the
  check dropped.
- Templates in the service data, unknown target keys, and unknown devices,
  areas, floors, labels or services cause a denial.
- Indirect services need their exact name in `tools.ha.services`.
- A call that resolves to no entity needs its exact name in
  `tools.ha.services`. This stops `conversation.process` and similar
  services.
- The service metadata from `get_services` is an allowlist. A call with
  target entities needs a declared entity target that accepts the domain of
  each entity (`target_not_declared`). Each data key must be a declared
  field (`unknown_field`). Sections of fields count as fields. Missing
  metadata causes a denial (`service_metadata`).
- An explicit target entity of another domain than the service needs the
  exact service name in `tools.ha.services` (`cross_domain`). A wildcard
  such as `remote_bridge.*` does not permit it.
- `group.set` and `group.remove` act on `group.<object_id>`. That entity
  must be in the scope.
- Outputs are a short form of `control`, but not for indirect services and
  not for a service of another domain.
- `admin` passes every call unchanged. For the audit log, the executor
  finds the entities of an `admin` call: targets, entity and device IDs in
  the data, and group members, and saves their states before the call. If
  that scan cannot finish (for example a template in the data), the audit
  note says that the list can be short.
- While the registry is stale, every check that needs it fails.
- While the state cache is not loaded or not in sync, `ha.call_service`,
  `ha.get_state` and `ha.find_entities` fail (`states_unavailable`). The
  group check and the data scan read the cache.
- An unexpected error in a check causes a denial (`check_failed`) and an
  audit row. The log keeps the traceback.

Rules of the `self` tools: each spec kind has a strict model, and unknown
keys fail (`invalid_spec`). A state change trigger must name entities in
the read scope. A trigger spec has the forms in "Triggers".

The admin tools accept only the WebSocket commands in `tools/admin.py`.
Each change command has a reader for the previous version, which the audit
log keeps. If the reader fails, the change does not run. HA changes
automation, script and scene configuration only through REST, and the app
has no REST client yet.

`ScopeMonitor` resolves every scope again after each registry reload. If a
scope grew within the same definition version, it creates an HA persistent
notification and publishes `tools` / `scope_grown`. It stores the last
result in `tool_scope_snapshots`, so it also finds growth across a restart.
After growth, it stores the new result only when HA accepts the
notification. Otherwise the next reload sends it again.

### How to plug in a store

The knowledge, memory and self tools use the protocols in
`tools/stores.py`: `KnowledgeStore` (task-11), `HistoryStore` (task-10) and
`AgentStateStore` (task-13 to task-15). Set the store on `ToolsComponent`
in `default_components()`, before the app starts. Until then, those tools
return `unavailable`. The executor passes only
attached store IDs and the invocation's agent ID to a store.

`ToolsComponent.entities` takes an `EntitySearch` (task-11 sets it).
`ha.find_entities` first builds the candidates in the read scope. Then it
asks `EntitySearch` to rank only those candidates. Without it, or when the
catalogue is empty, the tool uses its word match.

### How to add a tool

1. Subclass `Tool` (`tools/base.py`). Set `name`, `group`, `description`
   and `args_model`. Set `changes_ha` if the tool changes HA, and `writes`
   if it changes HA or a store.
2. Put every check in `authorize`. It must not change anything.
3. Use only the prepared request in `run`.
4. Add the tool to `HA_TOOLS` or `STORE_TOOLS`.
5. Add an out-of-scope case to `CASES` in `tests/test_tool_executor.py`.
   The test fails for a tool without one.

Tools must never receive `AgentService`. `tests/test_tools_no_writer.py`
checks this.

## Approvals (removed)

TASK-159 removed the approvals package (`approvals/`), the change requests
(`change_requests/`) and the guard judge. The scope of the definition
decides each tool call. No call waits for a person. Fixed path rules
check the guarded files of a code agent (`code/guard_service.py`).

- The retired tools `operator.ask`, `operator.request_call`,
  `manage.list_approvals` and `manage.get_approval` stay in the registry.
  Each call fails with `tool_removed`.
- The API trusts `X-Remote-User-Id` only from the Supervisor peer
  (`172.30.32.2`, `http/users.py`). The pins use it for the user of a
  reply.
- No agent can subscribe to `call_service` events, at any level. Their
  data holds the service data of every call.
- The redaction of old approval action IDs and tags stays
  (`scheduler/redact.py`), because old records can hold them.
- The pin notices use the phone lookup of `pins/phones.py`: the `person`
  entity of each user and its mobile app device trackers. It refuses a
  service that does not exist, or a device name that more than one mobile
  app device has.

## Settings

The `settings` package owns the settings that the user changes in the
management UI (design section 7.2): API keys, budgets, price overrides,
the genai-prices auto-update, decision models and pin notices. Migration
`1000` adds the table `app_settings`. Each row is one setting as JSON.

Terms:

- **Stored value**: the value in `app_settings`, or `None`.
- **Default**: the value from the app options. A setting with no stored
  value uses it, so an existing `options.json` keeps working.

`SettingsComponent` must start before `ProvidersComponent`. Other areas use these parts:

- `settings.keys`: the `KeySource` of the providers. It reads the key on
  each call.
- `settings.providers_config(base)`: the `providers` option section with
  the stored values in place.
- `settings.subscribe(fn)`: `fn(names)` runs after each change, on the
  event loop. It must be fast.

Rules:

- No response, error text, change event or log line holds an API key. The
  API shows only a hint (the last four characters of a key with at least
  20 characters).
- `PATCH api/settings` validates every value before it stores any value.
- The genai-prices auto-update fetches from GitHub. It is off by default.
  Tests replace `UpdatePrices` with `ProvidersComponent(price_updater=...)`.

The UI embedding model is not part of this package. The knowledge area
owns it (`api/knowledge/settings`).

## How to invoke an agent

The `router` package handles every invocation (design sections 9.1, 9.4,
9.6, 9.7 and 18). `RouterComponent` is the only entry point. The scheduler
(task-15) and the integration (task-17: `hagent.invoke`, AI Task and
Assist) call it.

Terms:

- **Invocation**: one request to an agent from one source.
- **Lane**: the queue of one agent, or of one Assist conversation.
- **Path**: how the invocation got its result: `rule`, `agent_turn` or
  `fallback`.
- **Fallback reason**: why the router used the fallback.

### Entry point

```python
handle = await router.submit(
    InvocationRequest(
        agent_id,
        "invoke",  # invoke, ai_task, ai_task_evaluate, schedule, event, review, assist
        text=None,  # optional text; the agent receives it as data["text"]
        data={"reason": "..."},  # the caller data
        conversation_id=None,  # required for assist
        result_schema=None,  # an AI Task structure, if any
        caller={"automation_id": "..."},  # source metadata, for history only
    )
)
result = await handle.result()  # or: result = await router.invoke(request)
```

- `submit` returns at once. `handle.invocation_id` names the invocation.
  A cancelled `handle.result()` does not stop the invocation.
- `await router.cancel(invocation_id)` stops a queued or running
  invocation. Use it for `on_timeout: cancel`. The invocation records
  `cancelled`, and its turn writes nothing more.
- `router.add_result_listener(fn)` calls `fn` with each final result, also
  for invocations that no caller waits for (`wait: false`, or a resumed
  queue entry). Task-17 fires `hagent_result` from it. `fn` must be fast.
- `submit` raises `RouterNotRunningError` before start and during stop.

`InvocationResult` holds `status` (`ok`, `fallback`, `error` or
`cancelled`), `path`, `result`, `fallback_reason`, `error_code`, `error`,
`agent_version`, `rule_id`, `rule_version`, `turn_id` and `cost_usd`.
`result.to_data()` gives the response data of design section 9.2. The
error codes are stable: `agent_not_found`, `agent_off`, `busy`,
`queue_full`, `cancelled`, `no_last_result`, `fallback_error` and
`not_running`.

### Steps

1. `submit` refuses an agent that does not exist or is turned off.
2. `submit` applies the concurrency mode of the current definition:
   - `queued`: the invocation waits in the lane. At most `queue_size`
     invocations wait. One more gets `queue_full`.
   - `single`: if one runs or waits, the invocation gets `busy`.
   - `restart`: the router cancels the running and waiting invocations,
     then starts the new one. They get `cancelled`.
   - `parallel`: the invocation starts at once. At most `queue_size` run
     at the same time. One more gets `queue_full`.
   An Assist invocation uses the lane of its conversation in `queued`
   mode, with `assist_queue_size`. Each agent has one chat lane
   (`<agent>/chat:chat`) with the same mode and size. These lanes run
   outside the concurrency mode of the agent, so they never wait for
   background work. The chat messages of an agent run one at a time.
3. When the invocation starts, the router reads the agent again. The
   invocation keeps this snapshot to the end. A change to the definition
   therefore takes effect only between invocations. A turned-off agent
   gets `agent_off` here too.
4. The router collects the input values from the state cache (entities,
   and the entities of the input devices). After an app start, it waits
   up to `state_wait_seconds` for the first state load.
5. The harness of the agent runs the invocation (`harness/interface.py`).
   TASK-255.3 removed the pipeline harness with its handler chain.
6. The router sums the cost of the provider calls of the invocation, and
   records the result in `invocations`. The columns `pipeline_version` and
   `handler_chain` (migration `1300`) stay for the rows of old pipeline
   invocations.

### Fallback

`fallback_result` applies `on_failure` of the definition (the former
`fallback` field).

| `stop_reason` of the turn | Fallback reason |
|---|---|
| `budget` | `budget` |
| `provider_error` (after the retries) | `provider_unreachable` |
| `tool_call_limit`, `token_limit`, `request_limit` | the same name |
| `invalid_result` | `invalid_result` |
| `error` | `turn_failed` |
| the turn cannot start | `runtime_unavailable` |
| the app restarted during the run | `app_restart` |
| the app stopped during the run | `app_stopped` |

- `last_result`: the result of the last `ok` invocation with the same
  source key (the source, or `assist:<conversation ID>`). Dry runs and
  fallback results do not count. With no such result, the status is
  `error` with `no_last_result`.
- `fixed`: the value of the definition. The definition has no writes for
  the fallback yet, so the router applies no writes.
- `no_change`: status `fallback` with no result.
- `error`: status `error` with `fallback_error`.

### Queue and restart

The `invocations` table (migration `0600`) is the history and the queue.
The router writes a row with status `queued`, sets `running` when the
invocation starts, and sets the final status at the end.

- On start, the router records each `running` row as failed, with the
  fallback and the reason `app_restart`. It runs each `queued` row again,
  in the order of arrival, and gives the result to the result listeners.
- On stop, the router cancels the running invocations. Each records the
  fallback with the reason `app_stopped`. Queued rows stay `queued`. Their
  callers get `not_running`.

### Cost

The router sets `providers.meter.current_invocation`, a context variable,
in each invocation task. `Meter` writes it to
`provider_calls.invocation_id` (migration `0601`). The router sums the cost
when the invocation ends. Tasks that the invocation starts inherit the
value. The epoch summary runs at the start of a turn, so its cost belongs to
the invocation that starts the epoch.

### Chat retries

`RetryingChatModels` is the chat model factory of the `llm` tools
(`tools.models`, task-51.3). It wraps
each `MeteredModel` in a `RetryingModel`. The SDK clients do not retry
(`max_retries=0`). The router retries one model request, never a whole
turn, because a turn can change HA before a request fails. Each attempt
goes through the meter. Retryable errors: connection errors, timeouts,
HTTP 429 and HTTP 5xx. A spent budget, a missing key, an unknown price, a
spent quota and a rejected request are not retryable. Streamed requests
are not retried.

### Test invocation

`router.test(agent_id, definition=..., text=..., data=..., states=...)`
runs one dry-run invocation outside the queue. `POST api/agents/{id}/test`
calls it (see `docs/api.md`). The job of the test holds the sample states
over the state cache (`StateOverlay`), and the harness of the agent reads
them from the job. The pipeline turn runner (`TurnsComponent`) went with
TASK-255.3.

### Options

The `router` section of `options.json` holds the keys in `RouterConfig`
(`src/hagent_app/router/config.py`).

## Guardrails

The `guardrails` package enforces the core outside the agent (task-51.4,
design section 7.5).

- `runtime.py`: `InvocationGuard` and the context variable
  `current_guard`. The router sets a guard around the handler stage;
  backtests set one that counts no calls. `Meter.call` calls
  `check_call` before each reservation: a chat or decision call needs a
  model that the core allows, a rate under its price limit, and a free
  slot of `max_model_calls` (when it is null, the default, no limit
  applies). Else it raises `GuardrailError`, which the retry policy never
  retries.

## Triggers

The `scheduler` package runs the triggers of the agents (design sections
12 and 14, TASK-160). `SchedulerComponent` starts after the router. It
submits each invocation through `RouterComponent.submit`.

Terms:

- **Trigger**: an item of `scheduler_items` with the kind `trigger`. Its
  spec has `type` (`time` or `event`) and `deliver` (`code` or
  `conversation`).
- **Time trigger**: `cron`, `every_seconds`, `delay_seconds` or `at`.
- **Event trigger**: `entity_ids` (state changes) or `event_type`
  (another HA event type).
- **Code delivery**: an invocation with the source `schedule` (time) or
  `event`. The data has the block `trigger`, and the old blocks
  `schedule` or `subscription`.
- **Conversation delivery**: a turn of the model without the code. A
  pipeline agent gets an invocation with the source `review` and the
  reason `trigger` (`_review_request`). A code agent gets a wake with the
  reason `trigger` (`scheduler.conversation`, bound to
  `CodeComponent.wake_trigger`).
- **Job**: one APScheduler entry: `item:<item ID>` for a time trigger.
- **Own write**: a state change that a service call of the subscriber
  caused.

### Trigger specs

```json
{"type": "time", "delay_seconds": 900, "note": "check the boiler"}
{"type": "time", "at": "2026-12-01T06:30:00+00:00", "deliver": "conversation"}
{"type": "time", "cron": "30 6 * * 1-5", "data": {"room": "office"}}
{"type": "time", "every_seconds": 86400, "deliver": "conversation",
 "instructions": "Check the rules against the last day of history."}
{"type": "event", "entity_ids": ["sensor.room_a_temperature"],
 "debounce_seconds": 30}
```

- A time trigger takes exactly one of `cron`, `every_seconds`,
  `delay_seconds` and `at`. `at` needs a UTC offset. `delay_seconds` and
  `at` run once. The app then deletes the item.
- A cron expression uses the standard 5-field form, in the time zone of
  the app. Day of week `0` and `7` are Sunday. A spec cannot set both the
  day of the month and the day of the week.
- `note` and `data` go to the invocation in `data.schedule.note` and
  `data.data`. `data.trigger` holds the ID, the type, the delivery, the
  instructions, the due time and `missed_count`.
- The kinds `schedule` and `subscription` fail with `renamed`
  (`require_current_kind`). Migration `20261205122555_triggers` changed
  the stored items; `trigger_items_backup` keeps the old rows.

### Library choice

APScheduler 3.11.3 runs the jobs. APScheduler 4 is still a pre-release
(4.0.0a6, April 2025) with an unstable interface. The SQLAlchemy job store
keeps the jobs in a separate SQLite file (`scheduler.job_store`). A
separate file keeps the job store out of the migrated schema and away from
the write lock of the app database. The table `scheduler_items` (migration
`0800`) is the source of truth. On each start, the component makes the job
store match it and the definitions.

APScheduler 3 calls the job store on the event-loop thread. The job store
is small, so these calls are short. Each job refers to
`scheduler.component:fire_job` by name, with the installation ID and the
job ID as arguments. APScheduler ships no type information, so mypy
ignores its imports.

### Limits

The definition sets the limits (`scheduling`):

- `max_schedules` counts the triggers. The count
  and the insert run in one transaction.
- `min_interval_seconds`: a timer must be at least this far ahead. The
  smallest gap between the fire times of a cron schedule must be at least
  this. At fire time, a schedule run of the agent that comes less than
  this after its last submitted schedule run waits in memory until the
  interval has passed (`SchedulerComponent._defer`, task-51.3), then runs
  with its due time. A further run of an item that already waits is
  skipped (`skipped_min_interval`). The rule applies to both deliveries.
- `debounce_seconds` is a floor for the debounce of each event trigger.
  The first match starts the debounce period. The app delivers all
  matches of the period in one invocation (`count`, and the last
  `max_changes_per_delivery` changes).

### Missed runs

`APScheduler` reads the wall clock directly. The component therefore
applies the missed-run policy itself, before APScheduler starts. It takes
a `clock` argument for tests. For each job that was due while the app was
stopped, it takes the last missed due time:

- Less than `missed_run_grace_seconds` (600) late: one invocation, with
  `missed_count` set to the number of missed due times.
- A trigger with `deliver = "conversation"`: one turn, whatever the
  delay, with the same `missed_count` (TASK-160).
- Otherwise: no invocation, and a `skipped_missed` row in
  `scheduler_runs`.

Then the job moves to its next future due time. `scheduler_runs` also
records each submitted run and its result.

A time trigger of a turned-off
agent records one `skipped_agent_off` run and submits nothing
(`_fire_item`, TASK-78). `_fire_item` also drops a waiting run of the
item, so that `_release` ends.

The old job `wake:<agent ID>` of the minimum wake-up (removed by
TASK-160) is dropped from the job store at start. Its old runs in
`scheduler_runs` have no `item_id`.

### Event triggers and own writes

- The component holds one HA event subscription for each event type in use.
  It never subscribes to `call_service`, also not for a row that bypassed
  the tools.
- `ToolsComponent.calls` is the `ServiceCallObserver` of the tool executor.
  `ha.call_service` calls `call_started` before it sends the call, and
  `call_finished` after it, also when the call fails. `OwnWriteTracker`
  then links each state change to the agent whose call caused it.
- A change counts as an own write only for the agent that made the call.
  By default, an event trigger ignores own writes. With
  `include_own_writes: true`, it receives them.
- Before each delivery, the component reads the agent again. It drops the
  delivery if the agent is deleted or off. It runs the trigger spec
  check again against the current scope, so a narrowed scope stops the
  delivery (`denied`).
- Each delivered change has `origin` (`agent` or `external`) and `own`.
  The table `scheduler_events` records each matched event with its origin,
  the agent that caused it, and the outcome (`delivered`, `own_write`,
  `denied`, `dropped`).
- Before delivery, `redact` replaces approval action IDs
  (`HAGENT_ACCEPT_<id>`, `HAGENT_REJECT_<id>`) and approval tags in keys
  and values, at every depth.

### Agent state store

`SchedulerStateStore` is `ToolsComponent.agent_state`. It handles the kind
`trigger`. `default_components()` sets
`scheduler.state_store.rules` to `RulesComponent.agent_state`, which
handles the kind `rule`, and `scheduler.state_store.outputs` to
`OutputsComponent`, which handles the kind `output` (task-64).

The component follows `agents` change events. A deleted agent loses its
jobs and triggers.

### Options

The `scheduler` section of `options.json` holds the keys in
`SchedulerConfig` (`src/hagent_app/scheduler/config.py`). Rows of
`scheduler_runs` and `scheduler_events` older than `retention_days` are
deleted on start and each hour.
## Inspect routes

`InspectComponent` (`inspection/`) serves the read-only routes of the
inspect area (design section 7.2). `docs/api.md`, section "Inspect",
describes them.

- The component reads the tables of other areas with plain SQL in
  `inspection/queries.py`. It never writes.
- Each payload passes `scheduler.redact.redact`, so that an approval
  action ID never reaches the UI.
- Each response replaces the current API keys and the link secret with
  `[redacted]`. `default_components()` gives the component a function
  that returns these values. Values shorter than 8 characters are not
  replaced.
- Permissions resolve the scope with `tools.scope.agent_scope` and the
  last registry snapshot. The entity list comes from the state cache.
- The component registers a result listener and an activity listener on
  the router. It publishes `invocations` / `finished` and
  `invocations` / `activity`. A queued invocation sends no event until it
  starts.

## The integration link

The `link` package serves the WebSocket for the HA integration (design
section 6). `docs/link.md` is the protocol. `docs/link-messages.json` holds
example messages. The app tests and the integration tests both load it, so
that the two sides cannot drift apart.

Rules:

- `LINK_PATH` (`/api/link/ws`) is the only path that the Ingress guard does
  not check. The upgrade request must carry `Authorization: Bearer
  <secret>`. Otherwise the app answers 401 and does not open the
  WebSocket. `test_link.py` proves both points.
- The app creates the secret on the first start in `<data dir>/link_secret`
  (mode 0600). `GET api/integration` shows it. That route is guarded like
  every other route.
- `hello` holds every live agent. The integration removes devices of agents
  that are not in it.
- `invoke` calls `RouterComponent.submit`. The link applies `wait`,
  `timeout` and `on_timeout`. For `on_timeout: cancel` it calls
  `router.cancel`.
- `router.add_result_listener` gives each final result to the link. The
  link sends it as a `result` message, with `delivered` true if a waiting
  command got it as response data.
- `router.add_activity_listener` tells the link when an invocation starts
  or ends. The link then sends the agent snapshot with the new status.
- `set_enabled` uses `AgentService`. The link is a management surface, not
  an agent tool.
- Inside an app container, the link posts its host, port and secret to the
  Supervisor (`POST /discovery`, service `hagent`). `hagent/config.yaml`
  lists `hagent` under `discovery`.

The `link` section of `options.json` holds the keys in `LinkConfig`
(`src/hagent_app/link/config.py`).

### Attachments

`InvocationRequest.attachments` and `TurnInput.attachments` hold
`Attachment` objects (`common/attachments.py`). The request refuses types
outside
`ATTACHMENT_TYPES` and more than `ATTACHMENT_MAX_BYTES` in total. The
runner gives images and PDF files to the model as `BinaryContent`, and text
files as text marked as data. The queue row keeps the attachments as
base64, so a resumed invocation still has them.

## How to use the HA client and the state cache

- `await ctx.ha.call_service(domain, service, data, target=...)` returns a
  `ServiceResult` with the `context` that HA created. Its `context_id` links
  the call to its `state_changed` events. Give it to `OwnWriteTracker`.
- `await ctx.ha.subscribe_events(handler, event_type)` registers a
  subscription. The client subscribes again after each reconnect. The
  handler is a plain function. It must be fast and must not block.
- `ctx.ha.add_connect_listener(fn)` calls the async `fn` after each connect.
- `ctx.states.get(entity_id)` returns a `State` or `None`. The cache keeps
  its data while HA restarts. `ctx.states.stale` is true while the data may
  not match HA.

The client does no scope check. Agent tools must call HA only through the
tool executor, which checks the scope first.

## Radio store

`src/hagent_app/radio/` holds the app end of the radio tap (TASK-254.1)
and the radio store (TASK-254.2, design section 6).

| Module | Content |
|---|---|
| `__init__.py` | `RadioConfig` (the `radio` options), the parse of `radio_records`, `RadioSink`. |
| `schema.py` | The schema of the store file and its connections. |
| `store.py` | `RadioStore` (the component and the sink of the link), `Writer` (the writer thread), the derived events and the caps. |
| `reader.py` | The read queries. `RadioStore` runs them on two reader threads. |

The store is a separate SQLite file, `radio/radio.sqlite` in the data
folder, for three reasons:

- The rate: about 500 records a second live. The app database writes go
  through one worker thread that every agent uses.
- The size: several GB. The backup leaves the `radio` folder out
  (`hagent/config.yaml`), and the database snapshot does not include it.
- The lifetime: the data is a cache of what the tap sends. A deleted file
  costs only history.

The file has its own schema version in `PRAGMA user_version`
(`schema.SCHEMA_VERSION`). The app migrations do not apply to it. A file
with an unknown version does not open: the app starts without the store,
logs the error and shows it in `GET api/diagnostics`. To change the schema,
raise `SCHEMA_VERSION` and add the step to `schema.open_writer`.

Read interface (async, on `RadioStore`): `scanners()`, `devices(...)`,
`device(address)`, `history(...)`, `records_after(...)`, `gaps(...)`,
`present()`, `subscribe(listener)` and `subscribe_events(listener)`. The
docstrings of `reader.py` give the arguments. The link calls
`link_state(up)` when its first connection opens and when its last
connection closes. The minute rows and the device times trail
the raw records by up to one minute (`store.AGGREGATE_SECONDS`).

The load test `tests/test_radio_load.py` runs only with
`HAGENT_RADIO_LOAD_TEST=1`. It takes about 22 minutes and needs about 4 GB
of disk. Its part `test_write_rate_at_the_live_rate` measures the disk
writes in the steady state (a store full to its long window).

## How to add a migration

A migration file has the name `<version>_<name>.sql`. The version of a new
migration is a timestamp: the UTC time of its creation as 14 digits
(`YYYYMMDDHHMMSS`). `<name>` uses lower-case letters, digits and
underscores. Put the file in `src/hagent_app/storage/migrations/`. This
command gives the version:

```sh
date -u +%Y%m%d%H%M%S
```

Two branches cannot easily pick the same timestamp. Two files with the same
version stop the app start with `MigrationError`, and the test
`test_bad_migration_files` covers that rule.

The migrations before TASK-96 have a four-digit version (`0001` to `1520`).
Each area of the app owned a range of these numbers, for example 0500–0599
for knowledge. These files keep their versions, so a live database needs no
change. Do not add a new four-digit version. The test
`test_package_migration_names_are_valid` fails on one. Each timestamp is
larger than each four-digit version.

The version does not set the merge order. A branch can merge a version that
is lower than a version that already ran. The runner therefore applies every
version that is not in the `schema_migrations` table, in numeric order. It
does not apply only the versions above the highest applied version.

Rules for a migration file:

- Do not change a migration file after it merges. Add a new file instead.
- Do not write `BEGIN`, `COMMIT` or `ROLLBACK`. The runner applies each file
  and its `schema_migrations` row in one transaction. A failed file leaves
  no tables and no row.
- Create only the tables of your area. Use `STRICT` tables.
- A foreign key to a table of another area needs that table to exist first.
  Give your file a higher version than the file that creates that table. A
  new timestamp is higher than each existing version.

The app runs the migrations on each start, in `Database.open`.

## How to revert a migration

The runner has no down migrations. A release can install an older release
only when the older code can read the database. A migration that writes a
value outside the bounds of the release before it needs a revert file in
`src/hagent_app/storage/revert/`, with the name of the migration.

Migration `20261202074107_raise_runaway_limits` (TASK-109) has one. It
raises four default limits of the definitions and the setting
`sandbox_limits.runs_per_turn`. The release before it cannot parse these
values. The migration copies each row that it changes to the table
`runaway_limits_backup`, with the old JSON and the new JSON.

The live installation had not run this migration when it was written, so
its backup table holds each changed row. A database that ran an earlier
test build of the migration has no backup table. There the revert file
stops with "no such table" and changes nothing.

Before you install a release older than this migration:

1. Stop the app.
2. Make a copy of the database file (`hagent.db` in the data folder).
3. Run the revert file on the database:

   ```sh
   sqlite3 hagent.db < src/hagent_app/storage/revert/20261202074107_raise_runaway_limits.sql
   ```

4. Install the older release and start it.

The revert file puts the old JSON back in each row that did not change
after the migration. A row that changed keeps the change: only a field
that still holds the new value gets its old value. Then, in each row
(also a row written after the upgrade, for example an operator save or a
new agent), each of these limits above the bound of the older release
gets the old default: `worker.tool_calls`, `worker.model_calls`,
`budget.max_tool_calls`, `turns.fix_attempts` and `sandbox.runs_per_turn`. The file also removes
the row of the migration from `schema_migrations`, so a later upgrade runs
the migration again.

Migration `20261202120832_library_skills` (TASK-115) has one too. The
release before it has no definition field `library_skills` and refuses a
definition with it. The revert file
`src/hagent_app/storage/revert/20261202120832_library_skills.sql` removes
the field from each definition version and each built-in copy, removes the
setting `library_skills_default` and the row of the migration. The
selection of each agent is lost. Run it with the same steps.

Migration `20261204124430_code_job_models` (TASK-143) has one too. The
release before it has no definition field `models.jobs` and refuses a
definition with it. The revert file
`src/hagent_app/storage/revert/20261204124430_code_job_models.sql` removes
the field from each definition version and each built-in copy. Then it
puts back each summary model of a code agent that the migration removed
(table `code_summary_backup`). The job models of each agent are lost. Run
it with the same steps.

Migration `20261204160511_approval_recorded_only` (TASK-147) has one too.
The release before it does not read the column `approval_requests.recorded`.
It acts on a recorded request as on a live request, so an accept can carry
out the write for real. The revert file
`src/hagent_app/storage/revert/20261204160511_approval_recorded_only.sql`
sets each open recorded request to `failed`: a pending request, and an
accepted async request that the app did not deliver yet. Then it puts the
old unique key of the open requests back, removes the column and removes
the row of the migration. Run it with the same steps.

Migration `20261205011418_code_pins` (TASK-158) has no revert file. An
older release can read the database: it ignores the new tables and logs a
warning for the setting `pin_notify`. But the migrated operator questions
stay `cancelled`, so the older release does not show them again.

Migration `20261205123517_remove_approvals` (TASK-159) has a revert file.
The migration copies the tables `approval_requests`, `approval_answers`
and `code_requests` to backup tables (`*_backup`), then drops them. It
moves each pending stall question of a goal to a pin with the same ID. It
writes one denied audit row (reason code `approvals_removed`) for each
other pending request and change request. It moves the settings
`approvals` and `guard_judge_model` to `settings_backup_task159`, and the
approval rules of each definition to `approval_rules_backup`. The release
before it does not start without the dropped tables. The revert file
`src/hagent_app/storage/revert/20261205123517_remove_approvals.sql`
builds the three tables again from the backups, with their constraints
and indexes. It puts back the two settings and the approval rules where
the row has none, drops the backup tables and removes the row of the
migration. Run it with the same steps. Limits:

- A request that the migration wrote to the audit log is pending again in
  the old release.
- A stall question that became a pin is pending again, and the pin stays.
- A definition version that the new release wrote gets no approval rules.

Migration `20261210211643_knowledge_store_types` (TASK-231.6) has one too.
The migration gives each knowledge store an agent type, and it copies each
store that agents of two types use. The release before it has one set of
stores. The revert file
`src/hagent_app/storage/revert/20261210211643_knowledge_store_types.sql` is
one transaction. Run it with `sqlite3 -bail`, so that an error stops it and
changes nothing:

```sh
sqlite3 -bail hagent.db < src/hagent_app/storage/revert/20261210211643_knowledge_store_types.sql
```

The file puts the original store IDs, the attachments of machine agents
and the setting `no_agent_daily_budget_usd` back. It puts the store IDs back
in the records and the tool calls too. When only the upgrade turned vector
search off, it goes on again. An agent that attaches a copy and its original
keeps both IDs. The file cannot restore these things:

- Text that a pipeline agent wrote to a copied store after the upgrade.
  The copy stays as a shared store that no agent attaches. Move the text
  by hand.
- The embedding model of each type. When a type uses another model than
  before the upgrade, the file turns vector search off. Otherwise the older
  release embeds each text again, for a price.
- Vectors that a change of the model deleted.

The migration itself runs in one transaction at the start of the app. With
100,000 passages that each go into a copy, 50,000 invocation records and
100,000 tool calls (a database of 867 MiB), it took 14 seconds on a
development host. The revert took 8 seconds. The write-ahead log grew to the
size of the database, so the disk needs two times the size of the database as
free space.

Migration `20261218224337_drop_pipeline` (TASK-255.3) has a revert file.
The migration copies the settings of the pipeline harness to the table
`pipeline_settings_backup` and deletes them. Then it drops the tables of
the pipeline harness: the rules with their versions, statistics, backtests,
trials and shadow runs, the pipeline turns, the agent history, the
pipeline versions and rollbacks, and the changes of the manage tools. The
release before it does not start without these tables. The revert file
`src/hagent_app/storage/revert/20261218224337_drop_pipeline.sql` builds
them again, empty, puts the settings back and removes the row of the
migration. Run it with `sqlite3 -bail` and the steps above. The rows of the
dropped tables are gone: a pipeline agent of the older release starts with
no rules, no history and no turns. A stored pipeline agent stays in the
tables `agents` and `agent_versions`, so the older release finds it again.

## How to add configuration keys

The Supervisor writes the app options to `/data/options.json`. The core keys
are in `Config`: `port` and `log_level`. Environment variables override
them (see `load_config`).

Do not add fields to `Config`. Put the keys of your area in one JSON object
under the name of your area, and read them with `Config.section`:

```python
@dataclass(frozen=True)
class SchedulerConfig:
    min_interval: int = 60


config = ctx.config.section("scheduler", SchedulerConfig)
```

Missing keys take the defaults of the dataclass. Unknown keys cause
`ConfigError`. The Supervisor writes only the keys of the option schema
in `hagent/config.yaml`. To let the user set a key on the Configuration
tab, add it to `options`/`schema` there and to
`hagent/translations/en.yaml`. `test_app_package.py` checks that each
schema key is a field of the section dataclass.

## Providers and cost

The `providers` package makes all model calls. It has one interface for
each call type:

| Call type | Interface | Implementation |
|---|---|---|
| Chat | A Pydantic AI `Model` | `ProvidersComponent.chat_model(provider, model, agent_id=...)` returns a `MeteredModel` around `OpenAIResponsesModel` or `OpenRouterModel`. |
| Decision | `DecisionClient.decide(request, agent_id=...)` | `DecisionAdapter`. It calls `POST /v1/decisions` (OpenAI) or `POST /api/alpha/decisions` (OpenRouter) directly. |
| Embedding | `EmbeddingClient.embed(provider, model, texts, agent_id=...)` | `EmbeddingAdapter`. It calls `POST <base>/embeddings` on either provider. |

`agent_id=None` charges a call to the installation only, for example a
document embedding.

Terms:

- **Price table**: `PriceTable`. It computes a cost from token counts. The
  first layer that knows the model wins: the `price_overrides` option, then
  the daily copy of the OpenRouter price lists, then genai-prices (the
  price library of Pydantic AI).
- **Reservation**: the expected cost of a call, held against the budgets
  before the call starts. Parallel calls see each other's reservations.
- **Meter**: `Meter`. It reserves, records each call in `provider_calls`,
  and deletes the reservation.

Rules:

- Each call records input, cache-read, cache-write and output tokens, and
  the cost. For OpenRouter the cost is `usage.cost` from the response. For
  OpenAI it comes from the price table. For OpenRouter calls the meter also
  stores the computed cost and the drift between the two.
- Money columns hold integer pico-USD (1e-12 USD).
- The budget day is the local date of the app. The Supervisor sets the time
  zone of the app to the time zone of HA, so budgets reset at local
  midnight in the home. `Meter` takes a `clock` argument for tests.
- A call with no known price fails with `PriceUnknownError` before any
  HTTP request. Set `unknown_price_reserve_usd` to reserve a fixed amount
  instead.
- The adapters do not retry. They raise `ProviderHTTPError` with a
  `retryable` flag. The runtime decides on retries.
- Chat requests stream (TASK-76). `MeteredModel` with `stream=True` sends
  a streamed request and reads it to the end, also for a caller that wants
  one response. The SDK client of each chat model has the read timeout
  (`chat_read_timeout_seconds`, default 120 s, connect 10 s), so it limits
  each gap between chunks. Pydantic AI enforces `request_timeout` around
  the whole request (`chat_request_timeout_seconds`, default 900 s).
  `RetryingModel` enforces it around all its attempts and their waits and
  does not retry it. It retries a stream only before the first event.
  Native compaction (`HagentResponsesModel.compact_messages`) uses a copy
  of the SDK client with the request limit as read timeout, under the same
  deadline. Decisions and embeddings do not stream and keep a 60 s read
  timeout. For the cost of a failed stream, see the docstring of
  `providers/chat.py`.
- Code reads the keys through a `KeySource`. In the app it is the
  `SettingsKeySource` of the settings area: the key from the UI, then
  `HAGENT_OPENAI_API_KEY`, `HAGENT_OPENROUTER_API_KEY` and
  `HAGENT_ANTHROPIC_API_KEY`, then the
  `providers` section of `options.json`. A key goes only into the
  `Authorization` header (Anthropic: as the SDK sends it) of a provider
  request. Error texts pass through
  `redact`.
- With a `SettingsComponent`, the budgets, the price overrides, the
  decision models and `genai_prices_auto_update` come from the settings,
  with the options as defaults. A change takes effect without a restart.
- The daily budget of an agent is `budget.daily_usd` of its current
  definition. The meter reads it through `Meter.budget_lookup` on each
  reservation, so an edit applies to the next call. When the value is
  `null`, or the agent does not exist, the meter uses the
  `agent_budgets_usd` option for that agent, then the default agent budget
  (settings, else the option).
- The daily OpenRouter price refresh starts 60 seconds after app start.
  Tests set `refresh_openrouter_prices` to `false`.

The `providers` option keys are in `ProvidersConfig`
(`src/hagent_app/providers/config.py`).

The test fixtures are real responses with redacted IDs. Chat and embedding
fixtures come from `spikes/task-9/record_fixtures.py`. Decision fixtures
come from `spikes/task-5/samples/`.
## Ingress options

The `ingress` section of `options.json` has two keys (see
`docs/api.md`, "Ingress options"):

- `allowed_addresses`: the addresses and CIDR networks that can connect.
  The default is `["172.30.32.2"]`. For local development, set it to
  `["127.0.0.1", "::1"]`. The app logs a warning when the list differs
  from the default.
- `ui_dir`: the directory of the UI build. An empty value selects
  `frontend/dist` in the source checkout. See `frontend/README.md`.

Tests that connect to an app from `default_components()` must allow
`127.0.0.1` in their `Config`. `test_ingress.py` shows the pattern.

## Development settings

Outside an app container, set these environment variables:

| Variable | Meaning | Default |
|---|---|---|
| `HAGENT_DATA_DIR` | The data directory. | `/data` |
| `HAGENT_HA_URL` | The HA WebSocket URL. | `ws://supervisor/core/websocket` |
| `HAGENT_HA_TOKEN` | The access token. | the value of `SUPERVISOR_TOKEN` |
| `HAGENT_PORT` | The HTTP port. | `8099` |
| `HAGENT_LOG_LEVEL` | The log level. | `INFO` |
| `HAGENT_OPENAI_API_KEY` | The OpenAI API key. | the `providers` option |
| `HAGENT_OPENROUTER_API_KEY` | The OpenRouter API key. | the `providers` option |
| `HAGENT_ANTHROPIC_API_KEY` | The Anthropic API key (TASK-195). | the `providers` option |

Never commit a token or an `.env` file.
