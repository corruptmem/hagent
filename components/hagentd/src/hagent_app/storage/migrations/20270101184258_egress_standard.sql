-- TASK-321: the definition field machine.egress_standard is the switch for the standard
-- list of developer hosts. No table changes, and the switch is off for each agent of
-- today.
--
-- This migration is here for its number: the release before it refuses a definition with
-- the field. The revert file of the same name removes the field.
SELECT 1;
