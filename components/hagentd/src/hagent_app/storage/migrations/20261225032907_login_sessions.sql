-- TASK-267.1: the sessions of the people who signed in with HA.
--
-- token_hash is the SHA-256 of the cookie value, in hexadecimal. The app
-- never stores the value: a copy of the database opens no session.
-- user_id and name are the ID and the name of the HA user. The times are
-- seconds since 1970 (UTC). seen_at can be up to one hour old: the app
-- writes it only now and then.

CREATE TABLE login_sessions (
    token_hash TEXT PRIMARY KEY CHECK (length(token_hash) = 64),
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    created_at REAL NOT NULL,
    seen_at REAL NOT NULL
) STRICT;
