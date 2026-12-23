-- Token and price detail of each provider call (task-30).
--
-- reasoning_tokens is the part of output_tokens that the model used to
-- reason. The provider bills it as output, so cost_pusd already includes
-- it.
--
-- purpose says why the app made the call: turn, review, summary,
-- decision, embedding or recall. It is NULL for older rows.
--
-- The rate columns hold the price table rates that the meter used, in
-- pico-USD per million tokens. A cache rate is the input rate when the
-- price has no cache rate. All rate columns are NULL when no price was
-- known. The meter stores the rates of the call, because the price table
-- can change later.

ALTER TABLE provider_calls ADD COLUMN reasoning_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE provider_calls ADD COLUMN purpose TEXT;
ALTER TABLE provider_calls ADD COLUMN input_rate_pusd INTEGER;
ALTER TABLE provider_calls ADD COLUMN cache_read_rate_pusd INTEGER;
ALTER TABLE provider_calls ADD COLUMN cache_write_rate_pusd INTEGER;
ALTER TABLE provider_calls ADD COLUMN output_rate_pusd INTEGER;
