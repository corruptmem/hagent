# hagent-cli

hagent-cli is a command-line program in each machine. A machine is the system
container of one agent. The channel is the connection from a machine to
hagent. The program gives the agent each function of the channel as a command
of the form `hagent-cli NOUN VERB`.

`docs/hagent-cli.md` is the reference. The app writes the program to
`/hagent/bin/hagent-cli` of each machine.

## Rules

- `src/table.rs` holds each name, route, argument, error code and example. The
  help, the reference and the tests read this table. To change a name, change
  it there only.
- The channel decides what is allowed. The program adds no rule, holds no
  secret and guesses no scope.
- The program never sends a request a second time. After a cut connection it
  says when the result of a call is unknown. Two commands have an exception that
  the caller must ask for: `radio stream-records --reconnect` and `radio
  stream-events --reconnect`. They only read.
- The program never connects to a proxy and never waits for a terminal.

## Files

| File | Content |
|---|---|
| `table.rs` | The commands, the exit statuses and the error codes |
| `args.rs` | The command line |
| `request.rs` | The request of a command |
| `run.rs`, `socket.rs` | The commands over HTTP and over the HA WebSocket |
| `http.rs`, `signals.rs` | The transport, SIGINT and SIGTERM |
| `output.rs`, `error.rs`, `help.rs` | The text output, the failures, the help |
| `reference.rs` | The generator of `docs/hagent-cli.md` |

## Build and test

Run cargo in this folder: `.cargo/config.toml` sets the target.

- `mise run check-cli`: the format, clippy, the tests with a fake channel, and
  the tests against the real channel code of the app.
- `mise run cli-build`: build the release program into `dist/`. The app reads it
  there. Without this file, the app writes only a README to `/hagent/bin`.
- `HAGENT_CLI_WRITE_DOCS=1 cargo test reference`: write `docs/hagent-cli.md`.

A new channel route needs a command in the table.
`components/hagentd/tests/test_hagent_cli_routes.py` fails without one.

## Dependencies

`Cargo.lock` pins each version. The program has no TLS code: the channel is
local.

| Crate | Reason |
|---|---|
| `httparse` | It parses the head of an HTTP answer. A full HTTP client is larger and has proxy and retry rules of its own. |
| `serde_json` | JSON. `arbitrary_precision` keeps the digits of a number. `preserve_order` keeps the order of the keys, because the order of `variables` in an automation has a meaning. `raw_value` keeps the bytes of an answer. |
| `signal-hook` | SIGINT and SIGTERM in a thread, with no unsafe code here. |
| `tungstenite` | The WebSocket protocol for the HA commands. |
