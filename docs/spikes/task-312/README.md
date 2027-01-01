# TASK-312: the skills as files

A **skill** is a guide for one kind of work. The default agent got the text of a skill from
the tool `load_capability`. Now it reads the file of the skill with its shell. This
experiment compares the two ways.

## The method

`compare.py` starts one playground for each way. Each try has a new agent with one message.
Nine tasks need a skill, and two need none. Each task has 3 tries. The model is
`openai/gpt-6-luna` with the effort `low`. `judge.py` reads the saved steps and makes the
table.

```sh
git worktree add --detach /var/tmp/before 6f6b2aa5
PYTHONPATH=components/playground mise x docker-compose@5.8.1 -- uv run python \
  docs/spikes/task-312/compare.py 3 all \
  before=/var/tmp/before/components/default-template after=components/default-template
uv run python docs/spikes/task-312/judge.py
```

The keys and the access to Docker come from the variables of the playground.

## The result

`Read`: the tries in which the agent read the right skill. `Step`: the chat showed "Read the
skill NAME". `Rules`: the rules of the skill that the agent used, in all tries.

| Task | Skill | Read before | Read after | Step after | Rules before | Rules after |
|---|---|---|---|---|---|---|
| timer | systemd-services | 3/3 | 3/3 | 3/3 | 7/9 | 9/9 |
| service | systemd-services | 3/3 | 3/3 | 3/3 | 5/9 | 6/9 |
| rule | own-code | 3/3 | 3/3 | 3/3 | 1/9 | 0/9 |
| watch | own-code | 3/3 | 3/3 | 3/3 | 4/9 | 3/9 |
| helper | shell-and-sub-agents | 3/3 | 3/3 | 2/3 | 9/9 | 9/9 |
| long | shell-and-sub-agents | 1/3 | 0/3 | 0/3 | 3/6 | 2/6 |
| context | own-context | 3/3 | 3/3 | 3/3 | 3/6 | 4/6 |
| plant | plant-water (of the operator) | 3/3 | 3/3 | 3/3 | 6/6 | 6/6 |
| all | | 22/24 | 21/24 | 20/24 | 38/63 | 39/63 |
| sum, memory | none | 0 read | 0 read | - | - | - |
| paint | wall-paint (20 KB) | not tested | 3/3 | 3/3 | - | 6/6 |

The mean cost of a try was about the same (0.001 USD). The numbers "after" come from a later
run than the numbers "before", because the review changed the list and the paths.

- The skill of `paint` has its rule at the start. The shell gives only the last 16 KB, so
  the first `cat` loses the rule. In each try, the agent saw this, read the missing part and
  used the rule.

- An earlier run had other words in the list. The agent read the right skill in 21 of 24
  tries in both ways, but the step had other words in each try. So the list now gives the
  two lines of the command.
- In the task `rule`, most agents stop after the first step of the skill: they cannot save a
  version in the playground, and the skill tells them to change nothing then.
- In the task `long`, the agents know the way from `instructions.md` and read no skill.
- Three tries show only a large difference. No task tests a skill of another source.
