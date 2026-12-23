# Give each agent type its own knowledge stores

## Context and Problem Statement

The app has one set of knowledge stores and one embedding model. An agent
of each type can attach each store. The Settings screen has a Knowledge
page for each agent type, but a change on one page changes the model of
all types (TASK-231.5).

The operator decided (2026-12-09):

- Each agent type has its own knowledge stores and its own embedding model.
  Vectors of two types need no compatibility.
- The embedding settings are on the settings pages of the type. Machine
  agents have no stores.
- The embedding of documents charges the budget of the agent type of the
  store. The budget for calls of no agent (`no_agent_daily_budget_usd`)
  goes away.

This record gives the rules that follow, and the migration.

### Terms

| Term | Meaning |
|---|---|
| Agent type | The harness that runs an agent: `pipeline`, `code` or `machine`. The field `kind` of the agent holds it. |
| Store | A named collection of files and documents. An agent definition attaches it by its ID. |
| Passage | One part of a text in the search index. |
| Embedding | A vector of numbers that represents the meaning of a passage. A provider makes it for a price. |
| Model key | The provider, the model and the dimensions of an embedding model, as one text. |
| Entity catalogue | One search text for each Home Assistant (HA) entity. `ha.find_entities` ranks entities with it. |
| Reference store | The built-in store with the hagent documents. The app writes it on each start. |
| Budget hold | A record of a refused call. While it exists, the app starts no turn that pays from that budget. |

### Facts in the code before this decision

- **Vectors belong to a text, not to a store.** The key of
  `search_embeddings` is the content hash and the model key. Two stores
  with the same text share one vector.
- **One check sees each attachment.** `_check_stores` in `agents/store.py`
  runs in the transaction of each definition write.
- **The `manage` tools do not use attachments.** They read, search and
  write each store of the installation.
- **Agents hold store IDs in their files.** The app writes the definition
  into the `[core]` table of `agent.toml`, with the store IDs and the
  access. The code of an agent can also hold an ID, because the
  `hagent.knowledge` functions take `store_id`. The git history keeps old
  IDs.
- **Pipeline rules hold store IDs.** A context item of the type
  `store_file` names a store in the rule specification.
- **A machine definition can name stores.** `knowledge` is a common field.
  No part of the machine harness reads it.
- **The spend of a type counts calls with an agent only.** A call of no
  agent has no type in `provider_calls`.

## Decision

### 1. A store has one agent type

- Each store has an agent type. The app sets it when it makes the store.
- A type can have stores only when its descriptor has a new feature,
  `knowledge_stores`. `pipeline` and `code` have it. `machine` does not.
- A store with no type fails each check. No code path treats a missing type
  as a match.
- A store name is unique in its type, not in the installation.
- The operator can change the type of a store while no live agent attaches
  it. A private store and a built-in store keep their type. If the new type
  has another model, the app first shows the estimate and asks for the
  confirmation of section 3. The type, the name and the other fields change
  in one transaction.

### 2. One rule, applied at two places

One function compares the type of a store with the type of an agent. It is
in `agents/store.py`. Two places call it:

| Place | Paths that it covers |
|---|---|
| `_check_stores`, at each definition write | Create and edit through the API, an imported definition (the app has no import route, so an import is a create), copy, restore of a version, reset to default, sub-agents, the `manage` agent tools, the accepted `[core]` of a code agent, the approval of a harness request, and the check of a draft |
| `KnowledgeService`, at each call for an agent | The `knowledge.*` tools, `workspace.save_to_store`, the store context of a turn, store files of rules, and each `manage` tool for stores |

- The second place also protects a run that started with an older
  definition.
- An attachment with the wrong type fails with `store_type`. A machine
  definition with an attachment fails with `stores_not_supported`.
- The `manage` tools see only the stores of the type of the agent that
  calls them. `manage.create_store` makes a store of that type. A search
  with no store IDs searches the stores of that type only.
- The app has no definition templates today. A later template feature must
  save through `_check_stores`.
- The operator reaches all stores through the management API. One search
  there covers stores of one type only, because the query needs one model.

### 3. Each type has its own embedding model and queue

- Each type with stores has an embedding model setting, or none. With none,
  its search uses keywords only.
- The options `knowledge.embedding_provider`, `knowledge.embedding_model` and
  `knowledge.embedding_dimensions` give the default of each type. The default
  of `embedding_model` is empty, so a new install searches with keywords
  only. A model that the operator selects for a type replaces the default.
- Each type has its own embedding queue. A spent budget, a missing key or a
  provider error of one type does not stop the other type.
- The queue of a type holds the passages of its stores, the history
  passages of its agents, and the entity catalogue.
- The app embeds the entity catalogue and the reference store for a type
  only while the type has a live agent.
- Two types with the same model key share the vectors of equal texts. This
  is a saving, not a rule that other code can use.
- Only the operator can change the model. The setting is not in the
  settings history and not in the settings patch. So a restore of old
  settings and a `manage` tool cannot start a paid re-index.

**A change of the model:**

1. The app shows an estimate first: the number of texts with no vector for
   the new model, their tokens and the cost. The token count is the
   estimate that the budget reservation uses. The cost uses the price table.
2. The app refuses the save until the operator confirms the estimate. It
   needs no confirmation when no text needs a vector.
3. The app refuses a model whose provider has no API key. It also refuses a
   model with no known price, unless the option
   `unknown_price_reserve_usd` is set.
4. The search uses the old model until each text has a vector of the new
   model. A text that is new in this time has only a new vector, so keyword
   search finds it. A text whose agent has no budget does not stop the
   change. It gets its vector when the agent has budget, and the type does
   not pay for it. The estimate and the status name these agents. A refusal
   that only open reservations cause does stop the change for a short time.
5. Then the search changes to the new model.
6. When each text has a vector of the new model, also the texts of agents
   that had no budget, the app deletes the old vectors. It keeps them when
   another type uses that model.

Before step 6, a change back to the old model costs nothing for the texts
that still have their old vector. When the operator turns vector search off,
the app keeps the vectors of each model that the operator chose since the
last complete index. It deletes them when each text has a vector of another
model.

If a key goes away later, the type falls back to keyword search. Its status
gives the reason. The app loses no vector.

### 4. Each paid call has an agent or a type

These callers charge `no_agent_daily_budget_usd` before this decision. All
of them are embedding calls:

| Caller | Payer after this decision |
|---|---|
| Upload or replacement of a document | The type of the store |
| A file that the operator writes or restores | The type of the store |
| The reference store | The type of that reference store |
| The entity catalogue | The type whose queue makes the vector |
| The query of `GET api/knowledge/search` | The type of the searched stores |

Chat calls, decision calls and calls of the machine model relay always name
an agent. They do not change. Text that an agent writes still charges that
agent, and so its type. If the agent is of another type than the store, the
text charges the type of the store.

- The call record and the reservation get the type when there is no agent.
  The spend of a type then includes these calls.
- The meter refuses a call with no agent and no type, before any request.
  So no paid call is without a budget.
- A refused embedding call of a type stores no budget hold. Without this
  rule, one large upload could stop all turns of the type while the budget
  still has money for them.
- These calls still count as spend. A large re-index can use the daily
  budget of the type, and then its agents stop until the next day. The
  estimate shows the rest of the budget next to the cost.
- The app does not add the stored `no_agent_daily_budget_usd` to another
  budget. An app update must not raise a spending limit.

### 5. The migration

The migration is one SQL file. It runs in one transaction. A failure leaves
the database as it was.

**The type of each existing store:**

| Store | Result |
|---|---|
| Private store of an agent | The type of its owner |
| Live agents of one type attach it | That type |
| Live agents of two types attach it | One store for each type (see below) |
| No live agent attaches it | The type of the newest definition version that names it, also of a deleted agent. With no such version: `code` |
| Reference store | One for each type. The existing ID goes to `code`, and `pipeline` gets a second fixed ID |

A live agent can be turned off. An attachment of a machine agent does not
count. The migration removes it and keeps it in the backup table, because no
part of the machine harness reads it.

**A store of two types:**

- The migration copies the store with its items, document sections,
  versions and passages. Each side keeps its name, access and history.
- **The copy needs no new embeddings.** Its passages have the same content
  hashes, and both types start with the same model key.
- The code agents keep the original store ID, because the app cannot
  rewrite an ID in the code of an agent. The pipeline agents get the copy.
  The migration puts the new ID into their definition versions and rule
  versions. It also puts the ID into their invocation records and tool calls,
  because a backtest finds the past content of a store file by the store ID.
  It changes an ID only at its place in the JSON, not in text.
- The same rule applies to the private store of a pipeline agent that a code
  agent attaches. The copy becomes the private store of the pipeline agent.
  The original becomes a shared store of the code type. So no definition and
  no file of a code agent changes.
- **The two copies do not stay equal.** After the migration, a pipeline
  agent does not see what a code agent writes, and the reverse. This follows
  from the decision that no store is shared. The Knowledge screen shows a
  notice for each copied store.

**Settings:**

- Each type with stores gets the current model, also as the model that the
  search uses. So the update starts no re-index.
- The migration moves the stored `no_agent_daily_budget_usd` to the backup
  table. An old settings history entry with this name reads as "no
  setting".
- With the value 0, the operator allowed none of these calls. Then the
  migration turns vector search off for both types. The vectors stay.
- With no stored number, the limit was the option
  `installation_daily_budget_usd`. The migration cannot read the options, so
  the app applies the same rule for 0 at its first start.
- The app writes the old limit to the log one time.
- A call of no agent from before the migration has no type. It counts for
  no budget after the update. This affects the day of the update only.

**Agent repositories:** the migration changes no attachment of a code agent,
so `[core]` in `agent.toml` stays the same. The store IDs in old commits stay
valid too. An ID of a store that now has the type `pipeline` is the
exception: `_check_stores` refuses a `[core]` that brings it back.

### 6. The revert

The migration stores each row that it changes in a backup table. A revert
file puts the old rows back, as `components/hagentd/README.md` requires. A row
that changed after the migration keeps its change, with the old store ID. Each
store stays. A store whose name is not unique gets a suffix. An agent that
attaches a copy and its original keeps both IDs, because a definition cannot
have one store two times.

The revert cannot restore these things:

- **The shared content of a copied store.** Text that pipeline agents wrote
  after the update stays in the copy, as a normal store that no agent
  attaches. The operator must move it by hand.
- **The model of each type.** The older release has one model. If a type
  uses another model than before the update, the revert turns vector search
  off. Otherwise the older release would start a paid re-index at its first
  start.
- **Deleted vectors.** A model change deletes the old vectors at its end.
  The older release needs new ones, for a price.
- **The type of earlier spend.** The older release counts these calls as
  calls of no agent again.

### Known limits

- The migration and the revert remove the spaces between the JSON elements of
  a tool call that they change. The data stays equal, but a history search for
  text with `": "` does not find that call.
- An invocation record with `NaN` is not valid JSON for SQLite. It keeps the
  old store ID, so a backtest of that record does not find the past content of
  a copied store.

### Tradeoffs

- A copied store uses disk space two times, and its copies diverge.
- With two different models, the app embeds the entity catalogue two times.
- An agent with the `manage` group no longer reads the stores of other
  types.
- The option `max_vector_distance` stays one value for both types. The right
  value depends on the model. A value for each type can follow when two
  models need it.

## Alternatives Considered

For a store that agents of two types use:

- **Give the store to one type and detach the other agents.** This needs no
  copy. But the other agents lose documents that they use, with no decision
  of the operator.
- **Keep the store shared until the operator decides.** Nothing changes at
  the update. But the store then has two models and two payers, so each
  check, queue and budget needs a second path. The operator decided that no
  store is shared.
- **Stop the update until the operator decides.** The app has no screen
  before the migration runs, and an automatic update would leave the app
  stopped.

For the other points:

- **A default type for each store with no live agent.** This is simpler, but
  it ignores what the old versions show. The operator would correct more
  stores by hand.
- **The type as a part of the vector key.** This separates the types fully.
  But the migration would copy each vector, and equal texts would cost two
  times with the same model.
- **The new model in use at once, as before.** This needs no second model
  value. But the search finds fewer texts until the re-index ends, and a
  spent budget can make that take days.
- **The model as a normal harness setting.** This gives a history and one
  form of storage. But a restore of old settings or a `manage` tool could
  then start a paid re-index.
- **A separate embedding budget for each type.** This protects the agents
  from a large upload. But it brings back the kind of budget that the
  operator removed.

## More Information

- TASK-231.6 holds the plan. TASK-231.5 found the problem.
- [Host several agent harnesses behind one surface](2026-12-08-host-several-agent-harnesses-behind-one-surface.md)
  gives the descriptor and its features.
- [Make agents code-first](2026-11-28-make-agents-code-first.md) gives the
  agent repository.
- `docs/design.md` sections 13.3 and 13.4 describe the search and the
  stores.

- 2026-12-18: replaced by ADR 2026-12-18 "Run machine agents only" (`2026-12-18-run-machine-agents-only.md`).
