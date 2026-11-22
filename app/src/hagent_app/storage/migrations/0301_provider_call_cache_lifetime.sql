-- The prompt cache lifetime of each provider call (task-29).
--
-- cache_lifetime is the lifetime that the call used: in_memory, 5m, 30m,
-- 1h, 12h or 24h. It is the lifetime that the request named, or the
-- provider default when the request named none and the lifetime table
-- knows that default. It is NULL when the lifetime is not known, and for
-- older rows. cache_lifetime_sent is 1 when the request named the
-- lifetime.

ALTER TABLE provider_calls ADD COLUMN cache_lifetime TEXT;
ALTER TABLE provider_calls ADD COLUMN cache_lifetime_sent INTEGER NOT NULL DEFAULT 0;
