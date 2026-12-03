-- TASK-137: managed devices.
--
-- A managed device is an HA device that an agent defines with the self
-- tools or in agent.toml. The hagent integration creates it below the
-- agent device and puts on it each managed output whose spec names its
-- key. The HA identifier is "<agent_id>_device_<key>".
--
-- id is the item ID of the self tools. key names the device inside its
-- agent. spec is the checked spec as JSON (key, name and the optional
-- fields suggested_area and model), so that a later optional field needs
-- no migration.

CREATE TABLE managed_devices (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    key TEXT NOT NULL,
    spec TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (agent_id, key)
) STRICT;
