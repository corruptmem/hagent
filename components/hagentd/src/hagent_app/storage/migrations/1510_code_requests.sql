-- TASK-66.9.1: the change requests of code agents (design-code-first 7.3).
--
-- An agent asks for a change of the core with a file in requests/ of its
-- repository: requests/core.toml (a merge patch of the core),
-- requests/OPERATOR.md (the new operator instructions) or
-- requests/packages.toml (packages for the environment). After each agent
-- commit, the app reads these files from the new commit of main and stores
-- each new or changed file as one row.
--
-- kind is 'core', 'operator' or 'packages'. blob is the git object name of
-- the file at the commit: the app adds no row for the same blob again.
-- text is the file text. edited is the text after an edit of the operator,
-- or NULL. reason is the reason of the request. base_version is the
-- definition version when the app read the request.
--
-- status:
-- - 'pending': the operator did not decide yet.
-- - 'applying': the app locks, builds and checks the new environment of a
--   package request (TASK-66.9.2), or of its revoke. A package request
--   needs no approval: it ends as 'approved' (applied) or 'rejected'. A
--   revoke ends as 'revoked', or back as 'approved' with the error.
-- - 'approved': the operator approved it. result_version is the new
--   definition version.
-- - 'rejected': the operator rejected it, or the change failed (error).
-- - 'revoked': the operator revoked an applied package request; the app
--   restored the earlier requirements.
-- - 'superseded': a later commit changed the file before a decision.
-- - 'withdrawn': a later commit removed the file before a decision.
-- - 'invalid': the request did not pass the validation (error). The
--   operator does not see it as pending, and the app sends no notice.
--
-- note is the text of the operator for the agent. decision_commit is the
-- operator commit of requests/decisions/<id>.toml, or NULL while that
-- commit is not made: the app then tries again at the next intake. detail
-- is JSON for the kind: for packages, lock_diff (the added, removed and
-- changed packages of uv.lock), previous (the requirement of each
-- requested name before the change, or null), dropped (the dropped tables)
-- and stage (the failed build step).

CREATE TABLE code_requests (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('core', 'operator', 'packages')),
    status TEXT NOT NULL CHECK (
        status IN (
            'pending', 'applying', 'approved', 'rejected', 'revoked',
            'superseded', 'withdrawn', 'invalid'
        )
    ),
    commit_sha TEXT NOT NULL,
    blob TEXT NOT NULL,
    text TEXT NOT NULL,
    edited TEXT,
    reason TEXT NOT NULL,
    base_version INTEGER,
    result_version INTEGER,
    note TEXT,
    error TEXT,
    detail TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    decided_at TEXT,
    decision_commit TEXT
) STRICT;

CREATE INDEX code_requests_agent ON code_requests (agent_id, created_at);
CREATE INDEX code_requests_kind ON code_requests (agent_id, kind, created_at);
