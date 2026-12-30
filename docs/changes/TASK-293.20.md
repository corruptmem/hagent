- `python -m hagent_app.backup export --machines` adds the root file system of each
  machine to the export (TASK-293.20). The app must run. The restore keeps these
  files, and the app makes each machine from them before the first start of its
  agent. The command names each machine that is in the export and each one that is
  not. An agent whose machine is not in the export does not start with an empty
  machine: a person decides. `deploy/standalone/README.md` gives the steps of a move.
- An export asks the app if both use the same data folder, and stops when they do not
  (TASK-293.20).
