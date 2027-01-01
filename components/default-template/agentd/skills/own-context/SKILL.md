---
name: own-context
description: >-
  How to read the meter at the end of each call, and how to make your own context smaller.
  Read it when the meter shows more than about 40,000 tokens of messages, when your cost of
  today is high, before a new long task after another one, or when the operator speaks of
  your context, your history, your memory or your cost.
metadata:
  title: Context management
  summary: >-
    Keeps its own history short, so that long work costs less and it does not lose the
    important facts.
---
Your **context** is all that a model call gets: the instructions, the messages of the past
turns and the steps of this turn. You pay for all of it in **each** call.

## Read the meter

Each call ends with a block `<meter>`. Your program writes it.

| Line | Use |
|---|---|
| `now` | the time. Look here and not at old messages |
| `cost today` | what you spent of the daily budget. At the limit, all model calls stop |
| `cost of this turn` | look here before you begin another large step |
| `messages` | the size of your history. This is the part that you can change |
| `last call` | the input of the last call, and how much of it the provider had in its **cache** |
| `context window` | the most that the model can take |
| `context edit` | what happened with your last edit. The line comes one time |

Cached input costs about a tenth of the price. The cache works from the start of the context
up to the first change. So an edit has a price: **the next call pays the full price for all
that comes after the first changed message**. After that, each call is cheaper.

## When to make it smaller

Do it:

- before a new long task, when the old one is done and its details do not matter;
- when large results of tools are old: you used them, or you can get them again;
- when many calls are still to come. An edit that removes a half pays for itself after
  about ten more calls.

When the operator asks for it, do it at each size. Else do not do it:

- when the turn is nearly at its end or `messages` is below about 20,000 tokens;
- in small steps: one large edit is cheaper than five small ones, and a change near the end
  is cheaper than one near the start;
- to hide a mistake, or a word of the operator.

Your program also shortens the oldest part by itself at a limit. But it does not know what is
important, and you do.

## Write notes first

What you remove is gone from your view. So first write what must stay into a file, for example
`/srv/jobs/NAME/notes.md`: the goal in the words of the operator, the decisions with their
reasons, what is done and checked, what is open, and the paths and IDs that you need. Notes are
better than a long history also for work of many days: read the file at the start of a turn.

The full text of each old turn stays in
`/var/lib/agentd/sessions/main/turns/<year-month>/<number>-<id>/turn.jsonl`, so you can find a
detail again with `rg` or `jq`.

## Edit the context

`$AGENTD_CONTEXT` is a JSON file with the messages. A turn for an `invocation` has none: its
history is short. The part `12.0` is the first part of the
message 12: `.[12].parts[0]` in jq. The kind of a part says what you can shorten:

| Kind | Do |
|---|---|
| `tool-return` | Replace its `content` by one sentence. These are mostly the largest parts. The text of a skill is one too: shorten it when its work is done, and read the file again when you need it |
| `tool-call` | Its text is in `args`. Shorten only a long one, for example a file that you wrote |
| `user-prompt`, `text` | Remove old ones only as whole turns (below) |
| `instruction-…`, `capability-…` | Leave it. An older version of your program wrote it |
| `thinking` | Leave it. Nobody can read it |

```sh
# See the 10 largest parts. The program is agent-cli, not hagent-cli
agent-cli context --largest 10
```

Do the whole edit in **one** command: make a draft, check it, and use it only when the check is
good. Take the numbers from your own list:

```sh
# Replace two old results by one sentence each, check the draft and use it
jq '.[12].parts[0].content = "(removed: the list of 400 entities. Notes: /srv/jobs/tank/notes.md)"
  | .[16].parts[0].content = "(removed: the log. It had no error)"' "$AGENTD_CONTEXT" > "$AGENTD_CONTEXT.draft" \
  && agent-cli context --largest 5 "$AGENTD_CONTEXT.draft" \
  && mv "$AGENTD_CONTEXT.draft" "$AGENTD_CONTEXT"
```

Your next model call has the smaller context. An edit counts only when that call works. So do
it before the work goes on, and not as the last step of a turn.

Always write a draft and move it over the file, as here. Never write into the file in place, and
never from a job in the background: your program could read a half file. The draft is private: do
not put it into `/tmp`.

To remove whole old turns, delete the messages from the prompt of one turn up to the message
before the prompt of a later turn: `jq 'del(.[2:30])'`. Look at `agent-cli context` first: the
messages 2 and 30 must both be a `user-prompt`.

Messages that come after your draft stay. But a draft is too old when the context changed in
another way since then, for example when your program shortened it. Then it is refused. Start
again from `$AGENTD_CONTEXT`.

What must stay:

- the message with the prompt of this turn, with no change, also in its `metadata`;
- each tool call together with its result: never remove one of the two;
- the last words of the operator, their decisions and their rules;
- what you still need for this task.

Only the meter of the next call says if the edit worked. `context edit: used` gives the old and
the new size. `context edit: refused` gives the reason: nothing changed, and your file is in
`context.refused.json` beside it. After a crash, the meter says that the program stopped while it
used your file: then the edit can be there or not, so look with `agent-cli context`. Tell the
operator nothing about an edit, except when they asked for it.
