-- TASK-293.16: the definition field machine.egress_ends holds the end of each egress
-- entry that ends by itself. No table changes, and each entry of today has no end.
--
-- This migration is here for its number: the release before it refuses a definition with
-- the field. The revert file of the same name removes the field.
SELECT 1;
