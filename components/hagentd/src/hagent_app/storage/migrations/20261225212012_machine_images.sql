-- TASK-264.2: a machine agent starts from a published machine image
-- (design-machine section 19).
--
-- machine_images holds the images that this install put into Incus:
--   fingerprint  the ID of the image in Incus
--   sha256       the SHA-256 of the downloaded file
--   size         the bytes of the unpacked files
--   state        importing: Incus can have the image or not;
--                ready: Incus has the image
--   own          1 when this install added the image. hagent removes only
--                such an image, and only when nothing uses it.
--
-- An image that a person made in Incus has no row, so hagent never changes
-- or removes it.
--
-- machine_agent_images holds the image of each new machine agent:
--   address      the address that the person or the setting gave
--   url          the address of the file of this release
--   release      the name of the release, or NULL when the server shows none
--   sha256       the pinned SHA-256 of the file
--   size         the bytes of the unpacked files
--
-- An agent from before this migration has no row. Its machine stays as it is.
--
-- The template tables of TASK-210.30 go: no machine starts from a git
-- repository now. A machine that exists does not need its row. The setting
-- of the default template goes too.
--
-- Cost: two new tables and one trigger. The trigger deletes the row at the
-- soft delete of the agent.

CREATE TABLE machine_images (
    fingerprint TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('importing', 'ready')),
    own INTEGER NOT NULL CHECK (own IN (0, 1)),
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE machine_agent_images (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id) ON DELETE CASCADE,
    address TEXT NOT NULL,
    url TEXT NOT NULL,
    release TEXT,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE TRIGGER machine_agent_images_agent_deleted
AFTER UPDATE OF deleted_at ON agents
WHEN NEW.deleted_at IS NOT NULL BEGIN
    DELETE FROM machine_agent_images WHERE agent_id = NEW.id;
END;

DROP TRIGGER machine_templates_agent_deleted;
DROP TABLE machine_template_keys;
DROP TABLE machine_templates;
DELETE FROM app_settings WHERE key = 'machine.default_template';
