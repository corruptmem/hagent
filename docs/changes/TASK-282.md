- The history of an output no longer shows an old value with a new unit. The app
  now stores the unit of each write. After a change of the unit, the values of
  each unit have their own chart. Writes from before this release have no stored
  unit: their chart has the title "Values with no recorded unit".
- A write to an output fails, and stores nothing, when the unit of the output
  changes between the check of the value and the write.
