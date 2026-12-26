-- TASK-272: more kinds and options of managed outputs and inputs.
--
-- managed_outputs.state holds what goes with a value but is not the value, as a
-- JSON object, or NULL for nothing: {"available": false} when the agent said that
-- HA must show the output as unavailable, and {"last_reset": "<time>"} of a sensor
-- with the state class total.
--
-- managed_inputs.memory holds what the app must remember of an input but HA does
-- not show, as a JSON object, or NULL: the last mode of a climate input that was
-- not off, and the last speed or preset of a fan.
--
-- The release before this migration names its columns in each read and write, so
-- it ignores the new columns. It needs no revert file.

ALTER TABLE managed_outputs ADD COLUMN state TEXT;

ALTER TABLE managed_inputs ADD COLUMN memory TEXT;
