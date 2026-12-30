-- TASK-290: one pending operation for each automation (design-machine section
-- 5.16).
--
-- A pending operation is a write or an undo whose result in HA the app does not
-- know. It is the field ``started`` of the change. While it is there, no other
-- change and no other undo of this automation starts. The index makes a second
-- one impossible, for all agents and also after a restart.

CREATE UNIQUE INDEX machine_requests_operation
    ON machine_requests (json_extract(access, '$.automation_id'))
    WHERE kind = 'automation_change'
    AND json_extract(access, '$.started') IS NOT NULL;
