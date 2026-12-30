- `python -m hagent_app.backup export --machines` adds the root file system of each
  machine to the export (TASK-293.20). The app must run. The restore keeps these
  files, and the app makes each machine from them before the first start of its
  agent. The command names a machine that it cannot export, and the rest of the
  export stays valid. `deploy/standalone/README.md` gives the steps of a move.
