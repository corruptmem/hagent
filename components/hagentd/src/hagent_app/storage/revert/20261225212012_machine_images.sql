-- Revert migration 20261225212012_machine_images (TASK-264.2).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. components/hagentd/README.md ("How to revert a
-- migration") gives the steps. Run it with sqlite3 -bail, so that an error
-- stops it.
--
-- The older release needs the tables of the machine templates. This file
-- builds them again, empty, and drops the tables of the machine images. It
-- removes the setting of the default image and the row of the migration in
-- schema_migrations.
--
-- Limit: the rows of the dropped tables and the setting of the default
-- template are gone. The images stay in Incus.

BEGIN;

DROP TRIGGER machine_agent_images_agent_deleted;
DROP TABLE machine_agent_images;
DROP TABLE machine_images;
DELETE FROM app_settings WHERE key = 'machine.default_image';

CREATE TABLE machine_templates (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    ref TEXT NOT NULL,
    ref_kind TEXT NOT NULL,
    commit_id TEXT NOT NULL,
    base TEXT NOT NULL,
    setup TEXT,
    entry TEXT,
    ports TEXT NOT NULL,
    files INTEGER NOT NULL,
    bytes INTEGER NOT NULL,
    state TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL,
    applied_at TEXT
) STRICT;

CREATE TABLE machine_template_keys (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id) ON DELETE CASCADE,
    key TEXT NOT NULL
) STRICT;

CREATE TRIGGER machine_templates_agent_deleted
AFTER UPDATE OF deleted_at ON agents
WHEN NEW.deleted_at IS NOT NULL BEGIN
    DELETE FROM machine_template_keys WHERE agent_id = NEW.id;
    DELETE FROM machine_templates WHERE agent_id = NEW.id;
END;

DELETE FROM schema_migrations WHERE version = 20261225212012;

COMMIT;
