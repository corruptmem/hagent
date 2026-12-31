# Other coding programs as sub-agents

Codex, Claude Code and pi can work for you in this machine, at the model API of hagent.
Each call pays from your daily budget, and no program has an account of its own. The
machine has the base URLs and the dummy keys in its environment. Tested on 2026-12-30
with a scripted model: Codex 0.180.0, Claude Code 2.1.358 and pi 1.12.0.

Install a program only when the work needs it. `agent-cli` is there already and needs no
setting. An installation needs hosts of the web: see "Network" in your instructions.

Start each one as in "Sub-agents" of your instructions, with a brief in a file. Only the
command in the middle is another one:

```sh
# Start a sub-agent that wakes me at its end
tmux new-session -d -s search 'cd /srv/jobs/search; COMMAND < brief.md > result.md 2> log.txt; hagent-cli inbox add sub-agent "search ended with exit status $?. Read /srv/jobs/search/result.md"'
```

These programs know nothing of hagent. When one of them needs `hagent-cli`, say so in its
brief. They have no `--max-cost`, but Claude Code has `--max-budget-usd`. So use a cheap
model, and put `timeout 1800` before the command.

## Codex

Install the whole npm package `@openai/codex`. The single program file of a release is not
enough: newer models work through `codex-code-mode-host`, which must be beside it.

Codex does not read the base URL from the environment. Write `/root/.codex/config.toml` one
time:

```toml
model = "MODEL"
model_provider = "hagent"
# hagent refuses this tool when the operator did not permit web_search for you.
web_search = "disabled"

[model_providers.hagent]
name = "hagent"
base_url = "http://127.0.0.1:3180/llm/openai/v1"
env_key = "OPENAI_API_KEY"
wire_api = "responses"
```

`MODEL` is an OpenAI model of `hagent-cli self list-models` without `openai/`. The command:

```sh
codex exec --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox -
```

The long option is right here: the machine is the sandbox, and nobody can approve a
command. Do not use the fast mode: hagent refuses it. Codex also asks for hosts such as
`chatgpt.com`. The refusal of these does no harm.

## Claude Code

The npm package is `@anthropic-ai/claude-code`. It finds hagent by `ANTHROPIC_BASE_URL`,
which is set. The command:

```sh
env IS_SANDBOX=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 claude -p --model MODEL --dangerously-skip-permissions --disallowedTools WebSearch
```

`MODEL` is an Anthropic model without `anthropic/`. As root, the program refuses
`--dangerously-skip-permissions` without `IS_SANDBOX=1`. Do not use the fast mode.

## pi

The npm package is `@earendil-works/pi-coding-agent`. It needs Node.js 22.19 or newer. It
does not read the base URLs from the environment.
Write `/root/.pi/agent/models.json` one time:

```json
{"providers": {
  "openai": {"baseUrl": "http://127.0.0.1:3180/llm/openai/v1"},
  "anthropic": {"baseUrl": "http://127.0.0.1:3180/llm/anthropic"}
}}
```

The command, with `openai` or `anthropic` as the provider:

```sh
pi -p --provider openai --model MODEL
```

## Programs that do not work

- **Antigravity CLI.** It speaks only the Gemini API of Google. hagent has the form of the
  OpenAI API and of the Anthropic API, so there is no address to give it.
