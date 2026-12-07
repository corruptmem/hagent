-- TASK-198: the upstream provider of each provider call.
--
-- OpenRouter serves a model from one of several upstream providers. Each
-- upstream has its own prompt cache. The upstream of each call shows which
-- upstream served a call that lost the cache.
--
-- - upstream: the upstream provider that OpenRouter names in the response
--   (its "provider" field, a display name such as "Anthropic"), or NULL.
--   The meter writes it (providers/chat.py, upstream_of).
-- - A call to another provider, a call without a response, and a row of
--   an earlier release have NULL.

ALTER TABLE provider_calls ADD COLUMN upstream TEXT;
