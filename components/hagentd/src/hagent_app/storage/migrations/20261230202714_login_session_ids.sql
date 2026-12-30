-- TASK-293.14: the list of the sessions, with a way to end one.
--
-- id names a session in the API. It is random and tells nothing about the cookie, so a
-- person can see it. device is the browser and the system at the login, for example
-- 'Firefox on Linux'. It is NULL for a session from before this migration.
--
-- Cost: two ADD COLUMN and one short ID for each session. The release before this
-- migration can still read and write the table.

ALTER TABLE login_sessions ADD COLUMN id TEXT;
ALTER TABLE login_sessions ADD COLUMN device TEXT;
UPDATE login_sessions SET id = lower(hex(randomblob(8)));
CREATE UNIQUE INDEX login_sessions_id ON login_sessions (id);
