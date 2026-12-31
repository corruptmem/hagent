-- TASK-297.1: the manifest of a machine image: its skills and its settings
-- (design-machine section 3.5.1). The columns hold the bytes of the file.
--
-- machine_images.manifest: the manifest in the image. Empty: the image has none.
-- NULL: an older hagent imported the image and did not look.
--
-- machine_agent_images.manifest: the manifest of the image that the agent started
-- from, or NULL for none.
--
-- The definition field machine.template of the same task has no table. The release
-- before this migration refuses a definition with the field: the revert file of the
-- same name removes it.
--
-- Cost: two columns with no default, so SQLite writes no row.

ALTER TABLE machine_images ADD COLUMN manifest BLOB;
ALTER TABLE machine_agent_images ADD COLUMN manifest BLOB;
