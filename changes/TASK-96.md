- Development: CHANGELOG entries and migration versions no longer conflict
  between parallel branches (TASK-96). Each change adds its own fragment
  file to `changes/` instead of an `## Unreleased` section. The release
  step `mise run release X.Y.Z` writes the version section from the
  fragments, sets the version in `hagent/config.yaml` and deletes the
  fragments. A new migration uses the UTC time of its creation as its
  version (14 digits, `YYYYMMDDHHMMSS`). The existing migrations keep their
  four-digit versions, so the database needs no change.
