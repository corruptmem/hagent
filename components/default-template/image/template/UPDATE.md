# Take a new release of the template

hagent offers a newer release of the program that this agent started from. It is the branch
`template/VERSION` of the git origin. Nothing changed yet. The agent decides, and the
operator can ask for it. Do the steps in a quiet moment, one after the other.

A **release** is one commit with the clean files of a version. The first commit of
`/srv/agent` is a release too, so git keeps your own changes in the merge.

## The steps

```sh
cd /srv/agent
# 1. The way back when all else fails
hagent-cli version save 'before the new template'
# 2. Your own changes must be in commits
git status --short
# 3. Look at the release. ADDRESS is the field `origin` of the message
git fetch ADDRESS template/VERSION
git diff --stat HEAD...FETCH_HEAD
# 4. Take it
git merge --no-ff -X find-renames=40% -m 'Take the template VERSION' FETCH_HEAD
# 5. The packages, the service and the links. The old program goes on
image/update.sh apply
# 6. As the LAST command of the turn: start the new program
systemd-run --on-active=20 --timer-property=AccuracySec=1s systemctl restart agentd
```

- **A conflict in step 4** is usual for a file that you and the release changed.
  `git status` names it. Look at your own change (`git diff HEAD~1 HEAD -- FILE`, or an older
  commit). Take the file of the release (`git checkout --theirs FILE`) and add your change to
  it again. For `uv.lock`, take the file of the release, and run `uv lock` when you added
  packages. Then `git add -A && git commit --no-edit`. To stop: `git merge --abort`.
- **From v1.2**, the code moved from `src/agentd` to `src/agent_cli`, also your instructions.
  So a change of your instructions nearly always gives a conflict.
- **Do the steps 4 to 6 in one turn.** The merge moves files that the old program reads at the
  start of a turn. So a message in the seconds between your answer and the start of the new
  program can get an error in place of an answer. The operator can then write it again.
- **Step 5 needs the internet** when the packages changed: `pypi.org` and
  `files.pythonhosted.org` (both are in the default allowlist).
- **After the start**, look if your own changes still work. Then share the result and delete
  the offer: `git push ADDRESS main` (not with the automatic copy, which reads `main`
  itself), and `git push ADDRESS --delete template/VERSION`.
- **To refuse a release**, delete its branch. hagent offers it no more. The next release has
  its changes too.

## The way back

As the last command of the turn:

```sh
systemd-run --on-active=20 --timer-property=AccuracySec=1s \
  /srv/agent/image/update.sh back
```

It reverts the merge, and puts back the packages, the service and the state of an older
agent. Your later commits stay. When the script finds a problem, the present agent starts
again: `journalctl -u 'run-*'` has the reason. A revert to the saved version of the machine
always works, but it takes back everything since then.

git remembers a merge that you reverted. To take a release after a way back, first revert the
revert: `git log --oneline | grep Revert`, then `git revert --no-edit COMMIT`.

## What an update does not change

- The Debian packages. Newer agents use ripgrep: `apt-get update && apt-get install
  --yes ripgrep`. It needs the Debian hosts in the allowlist, so ask the operator for them.
- `/etc/hagent-image`: the version of the image that the machine started from. The version of
  the program is in `git log`.
- `agent-origin.service`: it only gives a new machine its git origin.
- `/hagent`: hagent keeps `hagent-cli` and the files there up to date itself.
