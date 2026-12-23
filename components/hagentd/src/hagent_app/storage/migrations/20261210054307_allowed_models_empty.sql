-- TASK-231.5: an empty list of allowed models becomes ["*"].
--
-- Each entry of <kind>.allowed_models is a pattern, and "*" allows each
-- model. The app read an empty list as "each model" before. This file
-- stores that meaning, so the Models page shows it.

UPDATE app_settings
SET value = '["*"]'
WHERE key LIKE '%.allowed_models'
    AND json_valid(value)
    AND json_type(value) = 'array'
    AND json_array_length(value) = 0;
