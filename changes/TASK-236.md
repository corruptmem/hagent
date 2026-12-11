- A turn of a code agent starts fewer git processes. The app reads the last
  commit itself, reads and stores files in groups, and makes no temporary
  index when the code did not change.
- The app makes the JSON schema of each tool once, not again in each turn.
