---
name: model-calls
description: Call chat models and decision models from your Python code with hagent.llm.ask and hagent.llm.decide. It explains the arguments, the answers, the errors, the test behaviour, the cost, and when a model call in code is worth it.
---

# Model calls from your code

Your code (the entry function, a script, a test or the `hagent` program)
calls models through the client library `hagent`. There are two functions:

- `hagent.llm.ask`: one question to a **chat model**. The answer is free
  text.
- `hagent.llm.decide`: typed questions to a **decision model**. A decision
  model gives each answer with probabilities.

Each call goes through the app. The app checks that the model is allowed,
applies the price limits and counts the cost toward your daily budget.

## The operator rules win

`OPERATOR.md` and `core.toml` can limit model calls, for example "a normal
cycle makes no model call". Follow them. They win over this skill and over
your own instructions.

## `hagent.llm.ask`

```python
from hagent import ToolError, llm

reply = llm.ask(
    model={"provider": "openai", "model": "gpt-5-mini"},
    question="Summarise these three alerts for the owner in two sentences:\n" + text,
    instructions="Write plain English. No lists.",  # optional, at most 4000 characters
    max_output_tokens=300,  # optional, 1 to 16000, default 1000
)
summary = reply["answer"]  # also: reply["model"] and reply["usage"]
```

- The model gets **no tools and no history**. Put everything that it needs
  in `question` (at most 20,000 characters).
- The model must be your fallback model, your summary model or a model in
  the model allowlist of `core.toml` (`guardrails.models`). Another model
  fails with `model_not_allowed`.
- Set `max_output_tokens` to the length that you need. Output tokens cost
  money.

## `hagent.llm.decide`

One request holds one or more questions about the same `values`. Use one
request for related questions: it costs less than several requests.

```python
from hagent import llm

result = llm.decide(
    values={"motion_minutes_ago": 12, "door": "closed", "tv_power_w": 85},
    questions=[
        {"type": "yes_no", "name": "occupied", "text": "Is someone in the room?"},
        {
            "type": "choice",
            "name": "activity",
            "text": "What is the most likely activity?",
            "options": {
                "tv": "Watching TV",
                "away": "Nobody there",
                "other": "Something else",
            },
        },
        {
            "type": "score",
            "name": "comfort_need",
            "text": "How much does the room need heat now?",
            "levels": [{"label": "none"}, {"label": "some"}, {"label": "high"}],
        },
    ],
)
answers = result["answers"]
if not answers["occupied"]["refused"] and answers["occupied"]["probability"] > 0.8:
    ...
```

The questions use the format of a decision action:

| Type | Fields | Answer |
|---|---|---|
| `yes_no` | `name`, `text`, optional `yes` and `no` labels | `probability` of yes |
| `choice` | `name`, `text`, `options` (2 to 255, key to description) | `choice`, `probabilities`, `confidence` |
| `score` | `name`, `text`, `levels` (2 to 10, low first; `label`, optional `description`) | `score`, `probabilities`, `confidence` |

- Each answer has `refused`. When it is `true`, the model gave no usable
  answer. Your code must handle that case.
- Question names must be unique. A request has at most 50 questions.
  `values` holds at most 20,000 characters of JSON.
- Without `model`, the decision model of your pipeline settings applies.
  With `model`, it must be a decision model of the allowlist.

## Errors

Each failure raises `hagent.ToolError`. `err.code` is stable:

| Code | Meaning |
|---|---|
| `model_not_allowed` | The model is not allowed. |
| `no_decision_model` | `decide` has no model and no default model. |
| `model_call_limit` | The invocation used `worker.model_calls` model calls. |
| `tool_call_limit` | The invocation used `worker.tool_calls` calls. |
| `approval_required` | An operator rule needs approval for the call. Code cannot wait for approval. |
| `guardrail` | A price limit or the daily budget stopped the call. |
| `invalid_arguments` | The arguments are not valid. |

Always catch `ToolError` around a model call, and have a fallback that
does not need the model:

```python
try:
    result = llm.decide(values=values, questions=questions)
except ToolError as err:
    log_reason("decide failed", err.code)
    return rule_based_result(values)
```

## Tests and dry runs

- `hagent invoke` (a test of your entry function) runs **no** model call.
  `llm.ask` and `llm.decide` return a dry-run reply
  (`{"dry_run": true, ...}`) with no `answer` and no `answers`. Your code
  must not fail on that reply in a test.
- In a command (`run_command`), the library and `hagent llm ask` run the
  model call for real, also without `--live`. The call costs money.
- In unit tests, mock `hagent.llm` (for example with `monkeypatch`). A test
  that calls a real model is slow, costs money and gives a different
  answer each time.
- A shadow agent makes its model calls for real, under the budget.

## When a model call is worth it

A model call costs money and time (often seconds). Use one only when the
code cannot get the answer in another way:

- **Ambiguous or unstructured inputs**: free text, a message of a person,
  a sensor pattern that the rules do not know.
- **Rare edge cases** that your rules do not cover. Let the rules handle
  the normal case.
- **A summary for a person**: a notification text or a report.
- **A choice with fuzzy criteria**, when a fixed rule gives bad results.

Do not use a model call:

- for anything that a deterministic rule or a fitted model in `state/`
  can do. Fit a model from the history instead of asking each time;
- in each cycle of a frequent invocation. The cost and the latency add up;
- for a safety limit (for example a maximum temperature or a frost guard).
  A safety limit must be a fixed rule in code.

## Good practice

- **Cache** an answer when the same inputs come again. Keep the cache in
  `state/`, with a time limit.
- **Rate-limit** the calls: for example at most one call for each room in
  15 minutes. Keep the time of the last call in `state/`.
- **Record why** the code made the call: write the reason, the inputs and
  the answer to stdout or to the result log. A later turn can then check
  the decision.
- Give the model the smallest input that is enough. Fewer tokens cost less.
