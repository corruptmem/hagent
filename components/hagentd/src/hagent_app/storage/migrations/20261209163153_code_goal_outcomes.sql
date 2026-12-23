-- TASK-224: the outcome records of the goal verifier and the trajectory
-- judge.
--
-- A **goal outcome** is one verdict of the goal verifier on a claim
-- (accepted, rejected, or failed: the judge model gave no verdict) or one
-- review of the trajectory judge (steer or all_good). Each row holds the
-- invocation ID of the turn and the provider and the model of the turn
-- (models.chat of the turn), not the model of the verifier or the judge.
--
-- The usage block of the model catalogue reads the rows of each model in
-- short steps (providers/usage.py), through the index on (model, at). The
-- code retention deletes the rows of a turn with the turn
-- (code/retention.py), through the index on invocation_id.
--
-- The table is new and empty, so the migration rewrites no table.

CREATE TABLE code_goal_outcomes (
    id INTEGER PRIMARY KEY,
    invocation_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    kind TEXT NOT NULL
        CHECK (kind IN ('accepted', 'rejected', 'failed', 'steer', 'all_good')),
    at TEXT NOT NULL
);

CREATE INDEX code_goal_outcomes_invocation
    ON code_goal_outcomes (invocation_id);

CREATE INDEX code_goal_outcomes_model
    ON code_goal_outcomes (model, at);
