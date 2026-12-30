- The text output of `hagent-cli` shows each control character as an escape, also in a
  model answer, in a stream and in a list from Home Assistant. `--json` gives the exact
  data.
- `hagent-cli message ask --expires-at 1m` works, and a shorter delay is a usage error. A
  `--for` value that is too large also gives a usage error. The help of the code
  `not_ready` fits each command.
