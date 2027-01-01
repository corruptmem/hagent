# Take a new release of the template

hagent offers a newer release of the program that this agent started from. It is a branch of
the git origin, for example `template/VERSION`. Nothing changed yet. The agent decides, and
the operator can ask for it.

A **release** is one commit with the clean files of a version. The first commit of
`/srv/agent` is a release too, so git keeps your own changes in the merge. The merge is in a
second folder, here `/srv/agent-next` (take another name when you have this one). The
program in `/srv/agent` goes on until step 5.

## The steps

```sh
# 1. The way back when all else fails. Your own changes must be in commits
hagent-cli version save 'before the new template'
git -C /srv/agent status --short
# 2. The second folder, with the release. ADDRESS is the field `origin` of the message
git -C /srv/agent worktree add --detach /srv/agent-next
cd /srv/agent-next
git fetch ADDRESS BRANCH
git diff --stat HEAD...FETCH_HEAD
# 3. Take it
git merge --no-ff -X find-renames=40% -m 'Take the template VERSION' FETCH_HEAD
# 4. Look at your own changes in this folder, and correct them in commits
git diff FETCH_HEAD HEAD
# 5. The program, the packages, the service and the links
image/update.sh apply
# 6. As the LAST command of the turn: start the new program
systemd-run --on-active=20 --timer-property=AccuracySec=1s systemctl restart agentd
```

- **A conflict in step 3** is usual for a file that you and the release changed.
  `git status` names it. Take the file of the release (`git checkout --theirs FILE`) and add
  your own change to it again. For `uv.lock`, take the file of the release, and run `uv lock`
  when you added packages. Then `git add -A && git commit --no-edit`. To stop:
  `git -C /srv/agent worktree remove --force /srv/agent-next`.
- **From v1.2**, the code moved from `src/agentd` to `src/agent_cli`, also your instructions.
  So a change of your instructions nearly always gives a conflict.
- **Step 5** first gets and checks everything in a new folder of its own. It never deletes
  your folder: remove it after the update (`git -C /srv/agent worktree remove FOLDER`). With a fault there,
  nothing changed in `/srv/agent`: correct it and run it again. It needs `pypi.org` and
  `files.pythonhosted.org` when the packages changed (both are in the standard list of a new agent: see `egress.allow` in `hagent-cli self get`).
- **Your own files outside `/srv/agent` stay.** When you changed a file that a release also
  has, for example `/etc/tmux.conf`, the script writes the new one beside it as
  `/etc/tmux.conf.new` and names it. Compare the two before step 6. For
  `/etc/systemd/system/agentd.service` this is important: the new program needs its service.
- **Do the steps 5 and 6 in one turn.** An older program can read its files at the start of a
  turn. So a message in the seconds before the start of the new program can get an error in
  place of an answer. The operator can then write it again.
- **After the start**, look if your own changes still work. Then share the result and delete
  the offer: `git push ADDRESS main` (not with the automatic copy, which reads `main`
  itself), and `git push ADDRESS --delete BRANCH`.
- **To refuse a release**, delete its branch. hagent offers it no more. The next release has
  its changes too.

## The way back

As the last command of the turn:

```sh
systemd-run --on-active=20 --timer-property=AccuracySec=1s \
  /var/lib/agent-update/update.sh back
```

It makes a commit that takes the update back, and your later commits stay. It puts back the
saved packages, the saved files and the state of an older agent. When you changed one of
these files after the update, your version is beside it as `FILE.edited`. It goes back one
update. `journalctl -u 'run-*'` shows what it did.

To take the release again, make the second folder and run `git revert --no-edit COMMIT` there.
COMMIT is the commit "Go back to the program from before the update". Then go on with step 5.

**When the agent does not answer**, the operator opens a shell of the machine and runs
`/var/lib/agent-update/update.sh back`. This also ends an update that stopped in the middle,
for example with a power cut. Such a stop can leave a folder `/srv/agent-update.XXXXXX` of the
script: `git -C /srv/agent worktree list` shows it. The saved version of the machine always works too, but it takes
back everything since then.

## What an update does not change

- The Debian packages. Newer agents use ripgrep and `waitpid`: `apt-get update && apt-get
  install --yes ripgrep util-linux-extra`. It needs the Debian hosts in the allowlist. A new
  agent has them. An older one asks the operator for them.
- `/etc/hagent-image`: the version of the image that the machine started from. The version of
  the program is in `git log`.
- `agent-origin.service`: it only gives a new machine its git origin.
- `/hagent`: hagent keeps `hagent-cli` and the files there up to date itself.
