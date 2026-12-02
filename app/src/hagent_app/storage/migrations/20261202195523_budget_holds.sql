-- TASK-131: the refusals of a daily budget.
--
-- The meter stores one row when a reservation does not fit in a daily
-- budget: the budget of an agent (payer 'agent:<agent ID>') or of the
-- installation (payer 'installation'). needed_pusd is the reservation
-- that did not fit, in pico-USD.
--
-- A budget is spent while its rest is 0 or less, or while a row of the
-- same budget day exists and the rest is smaller than needed_pusd. A new
-- budget day, a higher budget or freed reservations make it free again.
-- The rows of an older budget day have no effect, and the meter deletes
-- them.

CREATE TABLE budget_holds (
    payer TEXT PRIMARY KEY,
    budget_day TEXT NOT NULL,
    needed_pusd INTEGER NOT NULL,
    held_at TEXT NOT NULL
);
