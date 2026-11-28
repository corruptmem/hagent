-- The code identity of the fix attempts of a fingerprint (TASK-66.8.2,
-- review S2). attempt_code is the code identity at the reload point of the
-- open attempt. failed_code is the code identity of the last failed
-- attempt. A reload gives a blocked fingerprint one more attempt only when
-- the code identity differs from failed_code.
ALTER TABLE code_fingerprints ADD COLUMN attempt_code TEXT;
ALTER TABLE code_fingerprints ADD COLUMN failed_code TEXT;
