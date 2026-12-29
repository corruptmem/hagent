- `mise run playground` starts the whole of hagent in containers: the app, the UI,
  hagent-cli, a Home Assistant with demo devices and up to four agents. It works with
  no model key. A stop deletes all its data. `components/playground/README.md`
  describes it (TASK-281.2).
- The new option `machine.image_origins` names origins that can serve a machine image
  over `http` or from a private address. The default is empty: nothing changes for an
  install (TASK-281.2).
