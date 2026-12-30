- `hagent-cli radio stream-records --for SECONDS` and `radio stream-events` end at their
  time also while the device is quiet or the app does not answer yet.
- `hagent-cli message stream` reads its input to the end when the text passes the limit of
  64,000 characters. The message keeps the first part, its title, its pin and its notice,
  and the program exits with 4. The help names the limit.
