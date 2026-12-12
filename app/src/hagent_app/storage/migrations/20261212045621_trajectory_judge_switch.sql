-- TASK-242: the operator switch of the trajectory judge of a code agent.
--
-- Terms:
--
-- - Trajectory judge: the harness TrajectoryJudge. A side model reviews
--   the turn of a code agent and can steer the agent.
-- - Old flag: capabilities.trajectory_judge of a definition. TASK-82.1
--   removed the capability flags. The definition model drops them on load,
--   so the old flag turned the judge off on release 0.6.0 only.
-- - Switch: the definition field trajectory_judge.enabled (default true).
--   Only a person changes it.
--
-- This migration maps the old flag to the switch, once. Each definition
-- of a code agent with the old flag false and no switch gets
-- trajectory_judge = {"enabled": false}. The migration keeps the old flag:
-- the definition model drops it on load. The model itself does not map
-- the old flag, because an agent can send old keys in a [core] table or in
-- a patch of a manage tool.
--
-- The release before this migration cannot parse the field
-- trajectory_judge. The file
-- storage/revert/20261212045621_trajectory_judge_switch.sql removes it
-- again (app/README.md, "How to revert a migration").

UPDATE agent_versions
SET definition = json_set(definition, '$.trajectory_judge', json('{"enabled":false}'))
WHERE json_extract(definition, '$.kind') = 'code'
    AND json_type(definition, '$.capabilities.trajectory_judge') = 'false'
    AND json_type(definition, '$.trajectory_judge') IS NULL;

UPDATE agents
SET builtin_definition = json_set(
    builtin_definition, '$.trajectory_judge', json('{"enabled":false}')
)
WHERE builtin_definition IS NOT NULL
    AND json_extract(builtin_definition, '$.kind') = 'code'
    AND json_type(builtin_definition, '$.capabilities.trajectory_judge') = 'false'
    AND json_type(builtin_definition, '$.trajectory_judge') IS NULL;
