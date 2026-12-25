-- TASK-267.2: the person who replied to a pin or saved a definition version.
--
-- user_id and user_name are the ID and the name of the HA user of the login
-- session. Both are NULL when the login was off. The name stays as it was at
-- that time, also after HA renamed or removed the user.

ALTER TABLE code_pin_replies ADD COLUMN user_name TEXT;
ALTER TABLE agent_versions ADD COLUMN user_id TEXT;
ALTER TABLE agent_versions ADD COLUMN user_name TEXT;
