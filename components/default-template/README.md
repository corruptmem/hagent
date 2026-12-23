# hagent-default-template

This repository is a machine template for
[hagent](https://github.com/corruptmem/hagent), an agent manager for Home
Assistant. It holds the default agent of a machine.

| Term | Meaning |
|---|---|
| Machine | A system container (Debian 13 with systemd) that hagent makes for one agent. |
| Template | A git repository that a new machine starts from. |
| Channel | The connection from the machine to hagent, at `/hagent/ipc/hagent.sock` and `http://127.0.0.1:3180`. |
| Inbox | The queue of the channel with the work of the agent, for example a chat message. |
| Operator | The person who owns the hagent install. |
| Allowlist | The list of the hosts that a machine can reach. Only the operator changes it. |

A new machine gets a copy of this repository in `/srv/agent`. The machine owns
its copy. The agent can change each file. hagent never changes the copy.

## Content

| Path | Purpose |
|---|---|
| `hagent-machine.toml` | The manifest. It names the setup script and the agent entry. |
| `setup.sh` | Makes the virtual environment (venv) `.venv` and the first commit. |
| `agent` | The agent entry. The service `hagent-template-agent` starts it. |
| `settings.env` | The settings of the agent. |
| `src/hagent_agent` | The agent: the inbox loop, the tools, the prompts, the instructions and its connection to the channel. |
| `tests`, `check.sh` | The tests and the checks. They use a fake channel and a fake model provider. |
| `uv.lock` | The versions and the hashes of all packages. |

## What the machine must have

- `/hagent/bin/hagent-cli`, the program for the channel. The hagent app puts it
  there. The agent uses it for each command, and so does the code that the agent
  writes.
- The packages of the hagent machine image: `python3` (3.13), `git`, `curl` and
  `ca-certificates`.
- [uv](https://docs.astral.sh/uv/).
- Two hosts on the allowlist: `pypi.org:443` and `files.pythonhosted.org:443`.

## The first start

hagent copies the files of this repository to `/srv/agent` with no git
history. Then `setup.sh` runs:

1. It installs the packages of `uv.lock` into `.venv`. uv checks each hash.
2. It puts `src/` on the path of `.venv`.
3. It makes the git repository with one commit on `main`. The commit message
   names the commit of the template (`Template-Commit`).

When `setup.sh` fails, hagent runs it again at the next start of the machine.
Its log is in the journal:

```sh
journalctl -u hagent-template -n 50
```

The chat history is in `/var/lib/hagent-agent`, not in the repository.

## Change the agent

Do these steps in `/srv/agent`:

1. Change the files.
2. Run `./check.sh`. It installs the test tools into `.venv`. It can take more
   than 2 minutes, so give the tool `shell` a time limit of 600 s. Do not run
   `./check.sh all` in a machine: its type check needs about 1 GiB of memory.
3. Commit the change to `main`.
4. Restart the agent. A restart stops the turn that runs. So the agent starts
   it with a delay, as its last action:

   ```sh
   systemd-run --on-active=20 systemctl restart hagent-template-agent
   ```

A change of `src/hagent_agent/instructions.md` needs no restart. It applies
from the next turn.

To change a package, edit `pyproject.toml`, and run `uv lock` and `./setup.sh`.

To go back, revert the commit and restart the agent. When the agent does not
start, the operator can revert the machine to a saved version in hagent.

## Take an update of the template

An update is a git merge. The operator must first put `github.com:443` on the
allowlist.

1. Save a version of the machine:

   ```sh
   /hagent/bin/hagent-cli version save 'before the template update'
   ```

2. Get the new commits. Do not use `--depth`: hagent cannot copy a shallow
   repository.

   ```sh
   cd /srv/agent
   git remote add upstream https://github.com/corruptmem/hagent-default-template.git
   git fetch upstream
   ```

3. Only at the first update: connect the history of the machine to the
   history of the template. This step changes no file.

   ```sh
   base=$(git log --format='%(trailers:key=Template-Commit,valueonly)' | grep . | tail -n 1)
   git merge -s ours --allow-unrelated-histories -m "Connect to the template" "$base"
   ```

4. Look at the changes, and merge them:

   ```sh
   git diff HEAD...upstream/main
   git merge upstream/main
   ```

5. Correct each conflict. Then run `./setup.sh` and `./check.sh`, and restart
   the agent as above.

A later update needs only the steps 1, 4 and 5, and `git fetch upstream`.

## Work on this repository

`./check.sh all` runs ruff, mypy and pytest. It needs uv and Python 3.13, and
nothing from the hagent repository.

This repository is public. Do not commit secrets, names, addresses or entity
IDs of a real home.

## Licence

This repository has the MIT licence. The file `LICENSE` has the text. The
holder of the copyright is "The hagent contributors".
