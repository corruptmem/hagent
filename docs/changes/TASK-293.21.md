- `hagent-cli` with `--json` writes an error as one JSON object on stderr: `code`,
  `message`, `retry_after` and `next`. Before, an error was always text. The exit
  statuses stay the same.
- `hagent-cli radio stream-records --reconnect` connects again after a cut connection,
  for example at an update of the app. It goes on after the last record that it got.
  `--for`, `--limit` and `--min-interval` hold over all connections.
  `radio stream-events --reconnect` also connects again, but the events of the pause
  are lost.
- `GET /radio/stream` without a resume point answers with the header `Hagent-Radio-Seq`:
  the seq before the first record of the stream.
