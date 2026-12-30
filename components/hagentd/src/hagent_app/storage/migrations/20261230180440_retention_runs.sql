-- One completed run per job for the storage report (TASK-293.10).
CREATE TABLE retention_runs (
    job TEXT PRIMARY KEY,
    finished_at TEXT NOT NULL,
    deleted TEXT NOT NULL
) STRICT;
