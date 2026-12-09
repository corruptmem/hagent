# Spike: model performance data for model choice by agents

Task: TASK-172. Date: 2026-12-09. Status: finding. No production code
changes.

## Question

Agents choose models in three places. A code agent chooses a model for a
delegation (`delegate_task` and its model menu). An agent chooses a model
for `llm.ask` or `self.ask_model`. The operator chooses a job model
(`[core.models.jobs]`, setting `job_models`). Today an agent sees prices,
the context window and reasoning support (`llm.list_models`,
TASK-157). It sees no measure of speed, reliability or quality. So an
agent that chooses a model can compare only the price.

This spike answers these questions:

- Which performance data can hagent give to an agent?
- Which source is accurate enough, cheap enough to keep, and private?
- Which fields go into the route, the tool output and the instructions?

## Terms

- **Meter row**: one row of the table `provider_calls`. The meter writes
  one row for each provider request.
- **Purpose**: the column `provider_calls.purpose`. It names the job of
  the call, for example `code_turn`, `code_judge` or `code_sub_agent`.
- **Time to first token (TTFT)**: the time from the send of a request to
  the first streamed event of the reply. The meter records it as
  `stream_stats.first_event_s`.
- **Decode rate**: output tokens per second after the first event. It is
  `output_tokens / (last_event_s - first_event_s)`.
- **Percentile**: the value below which a given share of the samples
  falls. The 50th percentile (p50) is the median.
- **Benchmark**: a fixed set of tasks with a score for each model.
- **Leaderboard**: a public table of benchmark scores for many models.
- **Elo score**: a rating from pairwise votes. People compare two answers
  and vote for the better one. A higher score wins more votes.
- **Twin**: the same model through another provider, for example
  `openai:gpt-6-luna` and `openrouter:openai/gpt-6-luna` (design section
  16).

## Recommendation

Use option 1 (measured by hagent) for speed, reliability and cost. Use
option 3 (an operator label) for quality. Do not import external benchmark
scores (option 2).

Reasons:

1. The meter already records the data for speed, reliability and cost.
   No new source, no new licence, no new network call. No home data
   leaves the installation.
2. The meter measures the real jobs of this installation: HA control
   turns, code turns with 70 000 input tokens and 90 % cache reads, and
   short judge calls. A public benchmark measures generic tasks.
3. No public source measures quality for HA jobs. The operator knows
   which model does which job well. One label per model carries that
   knowledge at almost no cost.
4. Each external source needs a map from its model names to
   `provider:model` and to its twins. Each new model needs a new map
   entry. The sources that cover current models need a key, attribution,
   or a paid licence for redistribution (see "Option 2").
5. A model with no meter rows still gets the label and the prices. So a
   new model is not blocked by a lack of data.

The bias of option 1 is real (see "Bias"). The tool output therefore
gives each metric per purpose, with the call count, never one number per
model.

## Data that the app has now

- **Model catalogue** (`providers/catalogue.py`, TASK-156): provider,
  model, name, context window, prices (input, output, cache read, cache
  write), reasoning support and efforts, first-seen time, sources. It
  joins genai-prices, the daily OpenRouter model list and the Pydantic AI
  model profiles.
- **Price table** (`providers/prices.py`): genai-prices, the daily
  OpenRouter prices, and the operator overrides.
- **`llm.list_models`** and **`self.list_models`**: the catalogue with
  the flags `price_known` and `allowed`. It is not in the eager set
  (`EAGER_TOOLS`, `code/capabilities.py`). The tool search defers it.
- **Meter rows** (`provider_calls`): for each call, `started_at`,
  `finished_at`, `provider`, `model`, `purpose`, `status`, `error`,
  input, cache read, cache write, output and reasoning tokens,
  `cost_pusd` and `cost_source`, `reasoning_effort`, `cache_lifetime`,
  `invocation_id`, `upstream`, and `stream_stats` (JSON with
  `first_event_s`, `last_event_s`, `events`, `estimated_output_tokens`).
  The unit of `cost_pusd` is pico-USD (10⁻¹² USD, `to_pusd` in
  `providers/prices.py`).
- **Code turns** (`code_turns`): status (`ok`, `failed`,
  `interrupted`), error, context tokens. The meter rows of a turn have
  `invocation_id = code-<agent_id>-<code_turns.id>`
  (`code/turn_rows.py`). So a join of turn outcome to model is possible
  in SQL.
- **Goal verdicts and judge steering**: the goal verifier keeps its
  verdicts in the goal file of the agent repository (`code/goal.py`). The
  trajectory judge steers through the turn history. The app database has
  no table for either. So the app cannot count verifier acceptance or
  steering per model without a new record.

## Option 1: measured by hagent

### Metrics

For each `provider:model` and purpose, over 7 days and 30 days:

| Metric | Source | Note |
|---|---|---|
| calls | count of meter rows | The confidence of each other metric |
| error rate | `status = 'error'` | Split by class: refusal (`cost_source = 'refused'`), timeout, other |
| TTFT p50, p90 | `stream_stats.first_event_s` | Streamed chat calls only |
| decode rate p50 | output tokens / (`last_event_s` − `first_event_s`) | Skip calls with fewer than 50 output tokens |
| cache hit ratio | cache read tokens / input tokens | Depends on the purpose more than on the model |
| cost per call | `cost_pusd` / 10¹², mean and p90 | Exclude `cost_source` `estimated` and `reserved` or show them apart |
| turn outcome | `code_turns.status` through `invocation_id` | Code turns only; the model of the turn is the model of its `code_turn` rows |
| verifier acceptance | needs a new record | See "Follow-up tasks" |
| judge steers | needs a new record | See "Follow-up tasks" |

### Measured sample (AC #2)

The lead read a 14-day sample from the live meter on 2026-12-09. It is
grouped by provider, model and purpose. It has calls, errors, mean input,
cache read, output and reasoning tokens, the mean call duration and the
cost sum. It has no TTFT, no decode rate, no error class, no turn outcome
and no verifier data. The raw file stays out of the repository. The
table below rounds the values and gives no agent names.

Total: 25 groups, about 159 000 calls.

| Provider:model | Purpose | Calls | Error % | Mean input | Cache read % | Mean output (reasoning) | Mean s | USD per call |
|---|---|---|---|---|---|---|---|---|
| openai:gpt-6-luna | turn | 93 303 | 0.26 | 69 600 | 88 | 808 (576) | 8.8 | 0.0021 |
| openai:gpt-6-luna | tool_summary | 22 475 | 0.08 | 5 200 | 0 | 289 (28) | 3.2 | 0.0008 |
| openai:gpt-6-luna | code_smart_search | 13 440 | 0.01 | 330 | 0 | 26 (0) | 1.4 | 0.00005 |
| openai:gpt-6-luna | code_sub_agent | 1 882 | 0.00 | 8 200 | 86 | 71 (17) | 3.1 | 0.0003 |
| openai:gpt-6-luna | code_judge | 1 382 | 3.18 | 15 500 | 0 | 154 (85) | 2.8 | 0.0019 |
| openai:gpt-6.1-terra | code_turn | 12 613 | 0.27 | 70 100 | 96 | 217 (67) | 8.5 | 0.0088 |
| openai:gpt-6.1-terra | handler | 1 802 | 0.39 | 58 000 | 87 | 434 (54) | 8.7 | 0.014 |
| openai:gpt-6.1-terra | code_sub_agent | 554 | 0.18 | 19 800 | 79 | 276 (86) | 8.6 | 0.0073 |
| openai:gpt-6.1-terra | code_compaction | 318 | 5.03 | 49 000 | 2 | 2 274 (1) | 45.2 | 0.060 |
| openai:gpt-6.1-terra | code_judge | 191 | 5.76 | 18 700 | 0 | 148 (96) | 5.6 | 0.025 |
| openai:gpt-6.2-sol | code_turn | 3 807 | 0.58 | 77 100 | 89 | 135 (18) | 5.5 | 0.026 |
| openai:gpt-6.2-sol | code_judge | 122 | 5.74 | 16 300 | 0 | 102 (61) | 2.8 | 0.043 |
| openai:gpt-6.2-sol | code_compaction | 78 | 3.85 | 53 100 | 0 | 1 614 (0) | 21.0 | 0.12 |
| openrouter:anthropic/claude-opus-5.5 | code_turn | 4 757 | 0.06 | 146 200 | 94 | 401 (142) | 6.2 | 0.105 |
| openrouter:anthropic/claude-opus-5.5 | code_goal_verify | 10 | 0.00 | 35 200 | 1 | 1 813 (847) | 24.2 | 0.31 |
| openrouter:anthropic/claude-opus-5.5 | code_advisor | 9 | 22.2 | 360 | 0 | 2 536 (1 435) | 28.4 | 0.052 |

The table leaves out 9 groups. Six have fewer than 20 calls. The other
three are `guard_judge` (412 calls; TASK-159 removed it), the pipeline
`summary` (111 calls, 38 % errors) and the pipeline `review` (1 595
calls, USD 0.0016 per call on gpt-6-luna).

What the sample shows:

- Within one purpose, the models differ in cost by more than one order of
  magnitude. For `code_judge`, a call costs about USD 0.002 on
  gpt-6-luna, USD 0.025 on gpt-6.1-terra and USD 0.043 on gpt-6.2-sol.
  The input size is the same (15 500 to 18 700 tokens).
- The judge purpose has an error rate of 3 % to 6 % on all three models.
  So the cause is probably the purpose, not the model. The sample does
  not split the errors by class.
- The mean call duration is similar across models for the same purpose
  (2.8 s to 5.6 s for `code_judge`; 5.5 s to 8.8 s for turns). The mean
  duration includes the read of a 70 000-token prompt. It is not TTFT
  and not a decode rate.
- Groups with 9 or 10 calls (`code_advisor`, `code_goal_verify`) are too
  small for any conclusion. The tool output must show the call count, so
  that an agent sees this.

### Bias

- **Purpose mix.** A model that does only light jobs looks cheap and
  fast. gpt-6-luna costs USD 0.00005 per `code_smart_search` call and
  USD 0.0021 per `turn` call: a factor of 40 on one model. A mean over
  all purposes of a model is therefore wrong. Compare models only within
  one purpose.
- **Time and agent mix.** The models ran in different periods. In the
  sample, gpt-6.1-terra ran code turns from 29 November to 5 December.
  Claude Opus 5.5 ran them from 6 December to 9 December. Different
  agents and tasks ran in each period. Even one purpose then compares
  different work. The output must give the period of each group.
- **Cache state.** The cache hit ratio depends on the purpose and on the
  cache lifetime of the request. It says little about the model.
- **Selection.** The operator chose a stronger model for harder work.
  Its turn outcome then looks worse than the outcome of a light model on
  easy work. Turn outcome per model is a weak quality signal for this
  reason.
- **Small counts.** A new model has few calls. The output shows `null`
  for a metric with fewer than 20 calls, and always shows the count.

### Accuracy

- Token counts and cost: exact where the provider reports usage. Rows
  with `cost_source` `estimated` or `reserved` are estimates (TASK-169,
  TASK-175). Show them apart.
- TTFT: exact for streamed calls. The value includes the queue time at
  the provider and the network time of the installation. That is the
  value that the agent waits for, so it is the right measure.
- Decode rate: an estimate. Hidden reasoning tokens send no text, so
  `last_event_s` − `first_event_s` can include reasoning time.
- Quality: not measured by option 1 today.

### Cost to build and keep

One SQL query over `provider_calls`, with an index on
`(model, purpose, started_at)`. A cache of the result for 10 minutes. No
new table for speed, reliability and cost. The verifier and judge counts
need a small new table (see "Follow-up tasks"). Maintenance is low: the
query uses columns that the meter already writes.

### Privacy

The metrics are aggregates of token counts, times and costs. They hold no
prompt text and no HA data. They stay in the app. An agent sees them
through its own tool call. No data leaves the installation.

## Option 2: external benchmark scores

### Sources

| Source | Content | Fresh | Machine-readable | Licence or terms |
|---|---|---|---|---|
| [genai-prices](https://github.com/pydantic/genai-prices) | Prices only | Each release | JSON and Python package | MIT (checked in the installed package metadata). The app uses it now. |
| [OpenRouter model list](https://openrouter.ai/docs/api/api-reference/models/list-all-models-and-their-properties) | Prices, context length, supported parameters (for example `tools`, `reasoning`) | Live | JSON API | OpenRouter terms. The app reads it daily now. |
| [OpenRouter model endpoints](https://www.openrouter.ai/docs/api/api-reference/endpoints/list-all-endpoints-for-a-model) | For each upstream provider: uptime, TTFT percentiles and throughput percentiles over the last 30 minutes | Live, 30-minute window | JSON API, one call per model | OpenRouter terms. The latency fields are `null` without an API key. |
| [Artificial Analysis](https://artificialanalysis.ai/data-api) | Intelligence Index, median TTFT and output speed, prices | Updated often | JSON API with a key | A free key with attribution. The docs state that redistribution needs a commercial package. Coverage of the models of this installation: not checked. |
| [LMArena leaderboard dataset](https://huggingface.co/datasets/lmarena-ai/leaderboard-dataset) | Elo score from human votes, by category | Periodic | Hugging Face dataset | The dataset licence: not verified in this spike. |
| [Berkeley Function Calling Leaderboard](https://gorilla.cs.berkeley.edu/leaderboard.html) | Tool-call accuracy | The page states "Last Updated: 2025-08-26" | CSV from the `bfcl-eval` package | Apache-2.0 for the data ([dataset card](https://huggingface.co/datasets/gorilla-llm/Berkeley-Function-Calling-Leaderboard)). The scores predate the current models. |
| [Epoch AI Benchmarking Hub](https://epoch.ai/benchmarks) | Scores on many public benchmarks | Periodic | CSV and Python client | Creative Commons Attribution for Epoch data ([terms](https://epoch.ai/benchmarks/use-this-data)). Third-party data keeps its own licence. |
| [models.dev](https://github.com/sst/models.dev) | Limits, prices, tool-call and reasoning flags | Community updates | JSON (`api.json`) | Licence: not verified in this spike. No performance data. |
| Provider model cards | Benchmark claims of the vendor | At release | Prose and PDF | Not machine-readable. Each vendor picks its own benchmarks. |

### Assessment

- **Data available.** The quality scores are generic: reasoning,
  coding, human preference, tool-call accuracy. None measures an HA
  control turn or a code turn of hagent.
- **Accuracy for these jobs.** Low. A high general score does not tell
  whether a model follows the turn contract, or how many steers it
  needs.
- **Freshness.** Mixed. The function-calling leaderboard is from August
  2025. Coverage of gpt-6.x and Claude Opus 5.5 is not checked in any
  source.
- **Bias.** Each source has its own task mix. A vendor model card shows
  favourable benchmarks.
- **Cost to build and keep.** High. Each source needs a fetch, a parser,
  a name map to `provider:model` and its twins, and a check of the terms.
  Each new model needs a new map entry. The best source for current
  models needs a key and does not allow redistribution in the free tier.
- **Privacy.** A fetch sends no home data. A fetch with a key identifies
  the installation to the source.

The OpenRouter endpoints route is the one external source with value. It
gives TTFT and throughput of each upstream provider of a model. It is a
30-minute window, so it shows outages, not long-term behaviour. It
measures traffic of all OpenRouter users, not of this installation.
hagent's own meter already measures what this installation gets. So this
spike does not recommend it now. A later task can add it as a live
"degraded" flag for OpenRouter models, if the meter shows a need.

## Option 3: an operator-set quality label

The operator sets a tier for a model in the settings: `light`,
`standard` or `heavy`, and an optional note of at most 200 characters
(for example "good at code review, slow"). The tier key is
`provider:model`. A twin does not inherit the tier.

- **Data available.** Only what the operator knows. That is the best
  available judgement of quality for this installation.
- **Accuracy.** As good as the operator. It can be wrong for a new model.
- **Bias.** The operator's view. It is explicit, so an agent can read it
  as such.
- **Cost.** One settings field and one column in the tool output. No
  fetch. No map.
- **Privacy.** None leaves the installation.

The job defaults of TASK-168 already state such a judgement:
gpt-6-luna for light jobs, Claude Opus 5.5 for the advisor. The label
makes that judgement visible to the agent at the time of choice.

## Comparison

| Criterion | 1. Meter | 2. External | 3. Operator label |
|---|---|---|---|
| Speed (TTFT, decode) | Yes, of this installation | Generic, or OpenRouter 30 min | No |
| Reliability (errors) | Yes, per purpose | OpenRouter uptime only | No |
| Cost per job | Yes, exact | No (prices only) | No |
| Quality for HA jobs | Weak (turn outcome); better with verifier counts | No | Yes, by judgement |
| Bias | Purpose and time mix | Task mix of the source | Operator view |
| Cost to build | Low | High | Very low |
| Cost to keep | Low | High (name maps, terms) | Low |
| Privacy | Stays local | No home data sent | Stays local |
| New model with no data | No values | Maybe | Yes, if the operator sets it |

## Design

### Catalogue route and tool output

Extend each model of `GET api/models/catalogue`, `self.list_models` and
`llm.list_models` with two optional fields:

```json
{
  "provider": "openai",
  "model": "gpt-6-luna",
  "tier": "light",
  "note": "fast and cheap; weak at long plans",
  "usage": {
    "window_days": 7,
    "by_purpose": [
      {
        "purpose": "code_sub_agent",
        "calls": 1882,
        "error_rate": 0.0,
        "ttft_p50_s": 1.1,
        "ttft_p90_s": 2.4,
        "decode_tps_p50": 95,
        "usd_per_call_mean": 0.0003,
        "usd_per_call_p90": 0.0009,
        "first": "2026-11-30",
        "last": "2026-12-07"
      }
    ]
  }
}
```

(The TTFT, decode and p90 values in this example are invented. The
sample has no such data.)

- `tier` and `note` come from the settings. `null` when not set.
- `usage` is `null` for a model with no meter rows in the window.
- Each metric of a purpose with fewer than 20 calls is `null`. `calls`
  is always present.
- Add an argument `usage` (`none`, `7d`, `30d`; default `7d`) and an
  argument `purpose` (a filter). The default output must stay small, so
  `by_purpose` holds at most the 5 purposes with the most calls.
- Add a sort argument: `price` (default) or `tier`.
- Turn outcome and verifier acceptance join later (see "Follow-up
  tasks").

The meter rows of an agent can show its work rhythm. The usage data is
therefore an aggregate over all agents of the installation. It holds no
agent ID. An agent sees the same numbers as each other agent.

### Model menu of `delegate_task`

The model menu is the main point of choice for a code agent. Each menu
entry gets a short note made from the same data, for example:

`gpt-6-luna — light — ~USD 0.0003 per sub-agent call, 7 d, 1 882 calls`

The menu shows the tier and the cost per call of the purpose
`code_sub_agent` only. It shows no other purpose, because of the purpose
bias.

### Eager set and instructions

Do not add `llm.list_models` to the eager set. `EAGER_TOOLS` holds the
most used tools of 326 live turns and the turn-contract tools (TASK-124).
A model choice is rare in a turn. The model menu of `delegate_task`
already carries the data for the most common choice.

Add one line to the instructions where a model is chosen (the
`delegate_task` description and the `llm.ask` description):

"To choose a model, call llm.list_models: it gives the operator tier,
prices and the measured cost, speed and errors of each model for each
job. Compare models only for the same job. Use the lightest tier that can
do the task."

## Measured TTFT and decode rate (2026-12-09, TASK-225)

Source: the live meter, the 14 days before 2026-12-09, streamed calls
only. Of 158 980 calls, 56 220 have `stream_stats`. TTFT is
`stream_stats.first_event_s`. The decode rate is the output tokens over
`last_event_s` − `first_event_s`, only for calls with at least 50 output
tokens. A group with fewer than 20 calls is left out. The table names no
agent.

| Provider:model | Purpose | Calls | TTFT p50 (s) | TTFT p90 (s) | Decode p50 (tokens/s) |
|---|---|---|---|---|---|
| openai:gpt-6-luna | turn | 31 878 | 4.27 | 6.72 | 231 |
| openai:gpt-6-luna | tool_summary | 7 661 | 0.53 | 1.78 | 187 |
| openrouter:anthropic/claude-opus-5.5 | code_turn | 4 821 | 3.15 | 5.22 | 180 |
| openai:gpt-6.1-terra | code_turn | 4 720 | 6.56 | 12.71 | 123 |
| openai:gpt-6.2-sol | code_turn | 3 785 | 2.90 | 5.34 | 113 |
| openai:gpt-6-luna | code_judge | 748 | 1.21 | 3.23 | 203 |
| openai:gpt-6-luna | code_smart_search | 640 | 0.48 | 0.98 | — |
| openai:gpt-6.1-terra | handler | 623 | 3.77 | 9.04 | 131 |
| openai:gpt-6.1-terra | code_sub_agent | 470 | 3.82 | 9.00 | 135 |
| openai:gpt-6-luna | guard_judge | 390 | 1.43 | 2.47 | (see below) |
| openai:gpt-6.1-terra | code_judge | 181 | 3.75 | 7.15 | 171 |
| openai:gpt-6.2-sol | code_judge | 115 | 1.78 | 2.97 | 250 |
| openai:gpt-6-luna | review | 72 | 4.19 | 6.08 | 239 |
| openai:gpt-6-luna | code_sub_agent | 37 | 1.53 | 3.41 | 192 |

Notes:

- `code_smart_search` calls have fewer than 50 output tokens, so they
  have no decode rate.
- The `guard_judge` rate (about 10 000 tokens/s) is not a decode rate: its
  output arrives in one event, so `last_event_s` − `first_event_s` is near
  zero. A decode rate needs at least two output events; the usage block
  must skip calls with one event.
- TTFT of a turn includes the read of a large cached prompt, so the TTFT
  of `turn` and `code_turn` is longer than that of the short jobs.

## Follow-up tasks

The task asks for a list, so this spike does not create them.

1. **Model usage query and tool fields.** Add the `usage` block to the
   catalogue route, `self.list_models` and `llm.list_models`, from
   `provider_calls` per model and purpose (7 d and 30 d). Add an index on
   `(model, purpose, started_at)`. Split errors by class. Cache for 10
   minutes. Update `docs/api.md`.
2. **Operator tier and note.** Add the setting `model_labels`
   (`provider:model` → tier and note). Show it in the settings UI and in
   the catalogue view. Set the defaults of the TASK-168 job models as
   suggestions, not as stored values.
3. **Model menu note.** Put the tier and the `code_sub_agent` cost per
   call into the note of each entry of the `delegate_task` menu. Add the
   instruction line to `delegate_task` and `llm.ask`.
4. **Goal and judge outcome records.** Add a small table for goal
   verifier verdicts and trajectory judge steers, with the turn
   invocation ID and the model of the turn. Then add the verifier
   acceptance rate and the steers per turn to the `usage` block.
5. **Measured TTFT sample.** Run the TTFT and decode-rate SQL of the
   "Metrics" table on the live meter, per model and purpose. Check that
   `stream_stats` is present on enough rows. Record the result in this
   document.
6. **(Optional, later) OpenRouter endpoint health.** Read
   `/api/v1/models/{author}/{slug}/endpoints` for the allowed OpenRouter
   models. Show a "degraded" flag when uptime or TTFT is far from normal.
   Only if the meter shows outages that this flag would catch.

## Sources

- genai-prices: <https://github.com/pydantic/genai-prices>
- OpenRouter, list all models:
  <https://openrouter.ai/docs/api/api-reference/models/list-all-models-and-their-properties>
- OpenRouter, list all endpoints for a model:
  <https://www.openrouter.ai/docs/api/api-reference/endpoints/list-all-endpoints-for-a-model>
- OpenRouter, latency and performance:
  <https://openrouter.ai/docs/features/latency-and-performance>
- Artificial Analysis data API: <https://artificialanalysis.ai/data-api>
- LMArena leaderboard dataset:
  <https://huggingface.co/datasets/lmarena-ai/leaderboard-dataset>
- Berkeley Function Calling Leaderboard:
  <https://gorilla.cs.berkeley.edu/leaderboard.html>
- Epoch AI Benchmarking Hub, use this data:
  <https://epoch.ai/benchmarks/use-this-data>
- models.dev: <https://github.com/sst/models.dev>
