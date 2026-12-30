-- Revert migration 20261230205052_webhook_secrets (TASK-293.17).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. components/hagentd/README.md ("How to revert a
-- migration") gives the steps. Run it with sqlite3 -bail, so that an error
-- stops it.
--
-- The older release checks no secret. So this file removes the decision on each webhook
-- port with a secret: the port waits for the operator again.
--
-- Limits: the secrets are gone.

BEGIN;

DELETE FROM machine_port_optins WHERE secret_way IS NOT NULL;

ALTER TABLE machine_port_optins DROP COLUMN secret_way;
ALTER TABLE machine_port_optins DROP COLUMN secret_header;
ALTER TABLE machine_port_optins DROP COLUMN secret_key;

DELETE FROM schema_migrations WHERE version = 20261230205052;

COMMIT;
