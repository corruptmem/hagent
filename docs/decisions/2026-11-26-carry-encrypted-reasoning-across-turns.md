# Carry encrypted reasoning across turns

## Context and Problem Statement

Each agent has one append-only history in epochs (design section 13.1).
Each finished turn adds one text entry: the request, the inputs, the tool
names, the status and the result. The reasoning of the model, the tool
arguments and the tool results do not go into later turns. Later turns
therefore derive earlier decisions again, and sometimes reverse them.

The user decided: "carry the encrypted reasoning across turns, we never
switch provider anyway". The history must stay append-only, because the
provider prompt cache covers most of the input. On the live installation,
the last 44 turns of one agent read 89 percent of their input tokens from
the cache (68.8M of 77.3M). One turn sends about 1.8M input tokens on
average, because each model request of a turn sends the whole context
again.

### Terms

| Term | Meaning |
|---|---|
| Reasoning item | An output item of type `reasoning` of the OpenAI Responses API. |
| Encrypted reasoning | The `encrypted_content` of a reasoning item: the reasoning in an opaque form that only the provider can read. Pydantic AI keeps it in `ThinkingPart.signature`. |
| Replay | The final model response of an earlier turn, with its encrypted reasoning, sent again in the prompt of a later turn. |
| Reasoning context | The request field `reasoning.context`: `current_turn` or `all_turns`. With `all_turns`, the model renders compatible reasoning items of earlier turns. |
| Stateless mode | Requests with `store` false (or Zero Data Retention). The provider keeps no response, so the request must carry the encrypted reasoning itself. |

## Spike result

Sources: the OpenAI reasoning guide (`developers.openai.com`, read on
2026-11-26) and the installed Pydantic AI 2.68 and `openai` packages. No
provider call.

**Provider behaviour (documented).**

- Reasoning items carry `encrypted_content` by default. The legacy
  `include: ["reasoning.encrypted_content"]` value still works.
- Models before GPT-5.6 render only the reasoning of the current turn.
  GPT-5.6 and later (also GPT-6 and GPT-6.1) render compatible reasoning
  of earlier turns by default. `reasoning.context` selects the behaviour
  on supported models.
- The response field `input_transformations` lists each reasoning item
  that the provider removed, with a reason:
  - `turn_boundary`: an earlier-turn item on a model that uses only
    current-turn reasoning;
  - `model_mismatch`: another model family, or a less capable model of
    the same family;
  - `organization_mismatch`: another organization or user;
  - `end_user_mismatch` (GPT-6.2 and later): another `safety_identifier`;
  - `prefix_mismatch` (GPT-6.2 and later): an edit or an insert before
    the reasoning item.
- A removed item is not rendered. The guide does not say how rendered
  earlier-turn reasoning is billed. It does say that reasoning tokens use
  space in the context window.

**Pydantic AI behaviour (installed code).**

- `OpenAIResponsesModel` asks for the encrypted content on each model
  with encrypted reasoning support, and keeps it in
  `ThinkingPart.signature`. hagent already stores it in the trace
  (`turns.messages`).
- When it is not set, Pydantic AI sends `reasoning.context` `all_turns`
  to each model that supports it (`openai_reasoning_context`).
- A replayed `ThinkingPart` goes out as a reasoning item with its item ID
  and `encrypted_content` (`openai_send_reasoning_ids`, on by default for
  reasoning models). The docstring warns that the API refuses a reasoning
  item without the item that followed it. So a replay must hold the whole
  response.
- Pydantic AI reads `input_transformations` only for Anthropic, not for
  OpenAI. hagent therefore copies it (see "Records" below).
- `responses.compact` (`OpenAIResponsesModel.compact_messages`) returns
  one `CompactionPart` with encrypted content. `MeteredModel` refuses it,
  because it is a model call outside the meter.

**Live models.** The live installation uses `gpt-6-luna` and
`gpt-6.1-terra`. Both are GPT-6 models before GPT-6.2, so
`prefix_mismatch` does not apply to them. The installed Pydantic AI
profile of each sets both flags
(`openai_supports_encrypted_reasoning_content` and
`openai_responses_supports_reasoning_context`), so both get replays. A
local check of the profiles confirmed this (no provider call). The
expected result is "rendered".

**Store mode.** hagent does not set `openai_store`, so OpenAI keeps the
responses (`store` true, the API default). The requests are not stateless.
They carry both the item IDs and the encrypted content, and both work.

**Token cost.** A replay adds its reasoning to the input of each model
request of each later turn of the epoch. After the first request, the
provider cache holds it, so most of it costs the cache-read price (0.1
times the input price). The stored size is characters of base64 text,
not tokens. The ratio of characters to rendered tokens is not documented,
so the bounds count characters and the measurement plan below finds the
ratio.

## Decision

Carry the final response of each ok main turn, with its encrypted
reasoning, after the turn entry in later turns of the same epoch.

- **What.** The final `ModelResponse` of the turn, whole: the signed
  `ThinkingPart`s and the `TextPart` answer. A turn whose final response
  has a tool call (for example the output tool of a structured result)
  stores nothing, because the tool call needs its tool return. Failed,
  stopped and cancelled turns, dry runs and forks store nothing.
- **Where.** A nullable column `history_entries.reasoning` (migration
  1370), written in the same transaction as the turn entry. It holds the
  provider, the model and the Pydantic AI message JSON with the usage set
  to zero.
- **When.** Only when the chat model profile supports encrypted reasoning
  and the reasoning context, and only for the same provider and model as
  the current fallback model. Else the prompt is the text entries only,
  in the same form as before. A model change therefore causes one cache
  miss, as it does without replays.
- **Prompt form.** The history becomes Pydantic AI message history: a user
  message with the entries up to a turn entry with a replay, then the
  replay as an assistant message, and so on. The entries after the last
  replay, a cache point and the invocation form the user message of the
  turn. The next turn repeats all these messages and adds to the end, so
  the prompt stays append-only. A test of the OpenAI request bodies
  checks this (`app/tests/test_reasoning_wire.py`).
- **Bounds.** `history.reasoning_turn_max_chars` (default 20,000) and
  `history.reasoning_epoch_max_chars` (default 100,000) in the definition.
  The runtime checks them only when it writes an entry. A stored replay is
  never dropped from a later prompt of the same epoch, so the cache prefix
  never changes. A value of 0 turns the replays off, also the stored
  ones. It is the manual kill switch for all epochs: that change rewrites
  the prompt once. The automatic fallback (see "Refusal") covers a
  refusal in one epoch.
- **Epochs.** A new epoch drops all replays. The summary model reads only
  the entry texts, so the summary works as before. A turn that started in
  an older epoch and finishes in a new one stores no replay.
- **Refusal.** When the provider refuses a request with replays before
  the first model response of the turn, the turn runs once more without
  replays. A refusal is an HTTP client error (4xx) that is not a key,
  permission, quota, rate limit or timeout error. A 404 counts, because
  OpenAI may answer it for an item ID of a stored response that it
  deleted (not verified, see the measurement plan). A 404 for a bad
  model name costs only the replays of one epoch. When the retry
  succeeds, the turn also sets `history_epochs.replays_off` (migration
  1370), so the rest of the epoch sends text entries only. The prompt
  then changes once, not on each turn. When the retry fails, the turn
  fails and the epoch keeps its replays: the failed retry shows that the
  replays did not cause the error. The runtime retries once only. A
  refusal after a tool call fails the turn, because a run again would
  repeat the tool calls.
- **Forks.** A fork gets the same replays as a main turn, so its snapshot
  matches the cache. It writes none. After a refusal and a retry that
  succeeds, a fork sets `replays_off` like a main turn. The flag only
  removes replays, so it does not change the fork's view more than a main
  turn would. A dry run (test invocation) also runs again without
  replays, but never sets the flag, because a test invocation must not
  change the agent. Until a main turn or a fork marks the epoch, each dry
  run sends one refused request.
- **Records.** The replayed messages stay out of the usage and the trace
  of the turn. A compaction row (kind `in_turn`, strategy `replay`)
  records for each turn the number of replays, their characters and the
  number of entries in the message history. The strategy `replay_off`
  records a refusal with its error. `HagentResponsesModel`
  (`providers/chat.py`) copies `input_transformations` into the response
  `provider_details`, so the trace shows each removed item and its
  reason. The stored replay drops the response-level provider details,
  because they describe the original request only.
- **Default.** The feature is on by default. The user decided this,
  because the live models are below GPT-6.2 (see "Live models").

The default bounds are not validated. No live data was read for this
task. A full epoch adds at most 100,000 characters to each model request,
and each request of a turn sends them again, mostly from the cache. The
number of tokens for these characters is not known: base64 text can
need one token for each one to three characters, and the rendered
reasoning can differ again. So the added input of a full epoch is between
a small share and about the size of today's input (about 1.8M tokens for
each turn). Step 1 of the measurement plan gives the real sizes from the
traces before the release. Choose the bounds again from that result.

Trade-offs:

- The replay of a turn does not have its original invocation and tool
  loop before it. On GPT-6.2 and later, the provider can therefore remove
  it with `prefix_mismatch`. The cost is then only the stored characters
  in the request. `input_transformations` in the trace shows it.
- The meter reservation counts the base64 characters as input tokens, so
  it reserves more than the request costs.
- An OpenRouter route of an OpenAI model has the same profile flags. Its
  replay form (reasoning details in chat completions) is not verified, so
  OpenRouter models never replay. The user uses OpenAI directly.
- A turn with a structured result ends with the output-tool call, so it
  stores no replay. Neither does an AI Task with a result schema. For
  such agents the feature does nothing until a follow-up replays the
  output call with its tool return.
- A refused replay costs one failed request. A client error that the
  replay did not cause, and that the retry does not repeat, also sets
  `replays_off`. The epoch then loses its replays until the next epoch.
  This errs on the safe side. A lasting error (for example a bad tool
  definition) fails the retry too, so it marks nothing. It costs one
  more request on each turn until the cause is fixed.
- The trace of a turn (`turns.messages`) holds only its own messages. The
  entries before the last replay are in the message history, not in the
  trace. The `replay` compaction row tells how many.
- The answer of a turn is in the prompt twice: in the entry text
  (`Result:`) and as the text part of the replay. The bounds count both.
  The text part must stay, because the provider refuses a reasoning item
  without the item that followed it.

### Built-ins and own code

hagent uses the Pydantic AI built-ins for the reasoning itself:

- `ThinkingPart.signature` and the part IDs hold the encrypted reasoning.
  hagent does not read or change them.
- `ModelMessagesTypeAdapter` stores and loads the final response whole.
- `Agent.run(message_history=...)` replays it. The `OpenAIResponsesModel`
  mapping turns it into a reasoning item and a message item, and checks
  with `accepts_stateless_artifacts` that the provider accepts the data.
- The default of `openai_reasoning_context` sends `all_turns`. The
  reasoning effort goes out as the unified `thinking` setting, as before
  (`providers/reasoning.py`).
- The model profile flags `openai_supports_encrypted_reasoning_content`
  and `openai_responses_supports_reasoning_context` decide which models
  get replays. hagent adds one rule: OpenRouter models never replay.
- The documented subclass hook
  `OpenAIResponsesModel._process_provider_details` adds
  `input_transformations`. Pydantic AI calls it for plain and streamed
  responses.
- The error classes of Pydantic AI (`ModelHTTPError` and its categories,
  for example `ModelRateLimitError`) decide what counts as a refusal.

hagent keeps its own code only for the rules of its history:

- **Storage.** Pydantic AI does not persist messages. The harness
  `StepPersistence` keeps a snapshot of the whole message history of one
  run. The history of an agent is a list of entries from many runs and
  sources, in finish order, so one column on the turn entry holds the
  replay. The trace (`turns.messages`) still holds the whole run.
- **Position, bounds and scope.** The replay goes after its entry, the
  bounds apply at write time, and only the same provider and model get
  it. These rules keep the epoch prompt append-only for the cache.

**Provider-native compaction.** A separate task evaluates
`responses.compact`. Note the interaction: the Pydantic AI mapping drops
all history before a `CompactionPart` (`_trim_before_compaction`). A
compaction item in the epoch history would therefore also drop the
replays before it. A new epoch drops them today anyway.

## Alternatives Considered

- **Keep text entries only.** No cost, but turns keep re-deriving and
  reversing decisions. The user refused it.
- **Replay the whole tool loop of each turn.** It would keep the prefix
  rule of GPT-6.2 and later, but it makes the history many times larger
  and repeats tool results that the history keeps short on purpose.
- **Use `previous_response_id`.** The provider chains stored responses,
  but each agent turn starts its own conversation from the epoch history,
  and concurrent turns and forks would need one chain each.
- **Drop old replays at the epoch bound.** It keeps the newest reasoning,
  but it rewrites the start of the prompt on each turn and so stops the
  provider prompt cache.
- **Use the harness `StepPersistence` as the store.** It saves whole run
  histories, not one response for each entry of an epoch, so it does not
  fit the entry history.
- **Use `responses.compact` for the epoch summary.** A separate task
  evaluates it (see above).

## More Information

**Measurement plan (production).** The lead runs these checks on the live
installation after the release:

1. **Stored size.** Before the release, this query on the turn traces
   gives the size that each ok turn would store, the signature characters,
   and the share of text answers (a test runs it,
   `app/tests/test_reasoning_carry.py`):

   ```sql
   SELECT t.agent_id, t.epoch, COUNT(*) AS ok_turns,
     SUM(json_extract(t.messages, '$[#-1].kind') = 'response') AS text_answers,
     SUM(LENGTH(json_extract(t.messages, '$[#-1]'))) AS last_chars,
     MAX(LENGTH(json_extract(t.messages, '$[#-1]'))) AS max_last_chars,
     SUM((SELECT SUM(LENGTH(json_extract(p.value, '$.signature')))
          FROM json_each(t.messages, '$[#-1].parts') AS p
          WHERE json_extract(p.value, '$.part_kind') = 'thinking')) AS signature_chars
   FROM turns AS t
   WHERE t.status = 'ok' AND t.dry_run = 0 AND t.messages IS NOT NULL
   GROUP BY t.agent_id, t.epoch;
   ```

   After the release, `SELECT agent_id, epoch, COUNT(reasoning),
   SUM(LENGTH(reasoning)), MAX(LENGTH(reasoning)) FROM history_entries
   GROUP BY agent_id, epoch` gives the stored size.
2. **Input and cache tokens.** Compare `provider_calls` input,
   cache-read and cache-write tokens for each turn before and after the
   release, per agent and per epoch position. The cache-read share must
   stay near the 89 percent of today. Input tokens that grow with the
   replay count show that the provider renders the replays.
3. **Rendered or removed.** Count the removal reasons in
   `provider_details.input_transformations` of the response messages in
   the traces, and the `replay` and `replay_off` compaction rows. A
   replayed `rs_` ID that no response lists as removed was rendered.
   Include an epoch that is older than the stored-response retention of
   OpenAI: it shows if the provider accepts the item IDs of a deleted
   response when the content is inline.
4. **Decision consistency.** Count turns that reverse a decision of the
   turn before, for example a heating target that flips back within one
   hour without an input change, before and after the release.

- 2026-12-18: replaced by ADR 2026-12-18 "Run machine agents only" (`2026-12-18-run-machine-agents-only.md`): the turns in the app are gone. A machine agent holds its own reasoning.
