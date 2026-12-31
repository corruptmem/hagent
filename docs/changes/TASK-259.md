- **Security.** `/hagent/ipc`, `/hagent/bin` and `/hagent/run` in a machine are now
  locked read-only disk devices of Incus. Root of the host owns their folders and files.
  In the machine, `nobody` is the owner of these files.
- **Upgrade: restart each machine.** Only the start of a machine brings it this
  change. A machine that was off during the update needs nothing more. hagent does
  not restart a machine that runs: the page of its agent shows "Restart the machine
  to finish the update" until you do it (`deploy/standalone/README.md`, section 7).
- The app keeps the files for the machines in new folders of the host, `tools/` and
  `run/` in `/var/lib/hagent-machines`. The folders `bin/` and `meta/` stay for the
  versions from before the upgrade.
- **Way back.** Prepare the machines before you start an older app: see "Prepare the
  machines for a version before TASK-259" in `deploy/standalone/README.md`.
- Only root in the machine can use the channel socket `/hagent/ipc/hagent.sock`, as
  before. Other users in the machine use `http://127.0.0.1:3180`.
