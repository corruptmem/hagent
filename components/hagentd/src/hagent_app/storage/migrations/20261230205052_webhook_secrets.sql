-- TASK-293.17: the secret of a webhook port. All three columns are NULL for a port with no
-- secret, so each port of today works as before.
--   secret_way     'header': a header holds the secret. 'hmac': a header holds the
--                  HMAC-SHA256 of the body.
--   secret_header  the name of the header
--   secret_key     'header': the SHA-256 of the secret. 'hmac': the secret, because the
--                  check needs it.
--
-- The older release does not read the columns: it would open a port with a secret to each
-- caller. The revert file of the same name closes such a port.
ALTER TABLE machine_port_optins ADD COLUMN secret_way TEXT
    CHECK (secret_way IN ('header', 'hmac'));
ALTER TABLE machine_port_optins ADD COLUMN secret_header TEXT;
ALTER TABLE machine_port_optins ADD COLUMN secret_key TEXT;
