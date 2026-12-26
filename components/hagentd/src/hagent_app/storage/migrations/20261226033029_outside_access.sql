-- TASK-274: the programs outside hagent that a person connected.
--
-- outside_access holds one row for each connected program. ``kind`` is
-- ``oauth`` (the program asked for access with OAuth) or ``token`` (a person
-- made a token). ``program`` is the name that the person sees. ``client_id``
-- and ``origin`` belong to OAuth: the ID of the client, and the origin of the UI
-- for which the access is valid. ``agents`` is a JSON list of agent IDs and
-- ``permissions`` a JSON list of ``message``, ``read`` and ``propose``. The
-- times are seconds since 1970 (UTC). ``used_at`` can be up to one hour old.
--
-- outside_tokens holds the SHA-256 of each secret value, in hexadecimal. The app
-- never stores a value. A refresh token works once: ``used_at`` is the time of
-- its use, and the row stays, so the app sees a second use.

CREATE TABLE outside_access (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('oauth', 'token')),
    user_id TEXT NOT NULL,
    user_name TEXT NOT NULL,
    program TEXT NOT NULL,
    client_id TEXT,
    origin TEXT,
    agents TEXT NOT NULL,
    permissions TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL,
    used_at REAL
) STRICT;

CREATE TABLE outside_tokens (
    token_hash TEXT PRIMARY KEY CHECK (length(token_hash) = 64),
    access_id TEXT NOT NULL REFERENCES outside_access (id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('access', 'refresh', 'token')),
    expires_at REAL,
    used_at REAL
) STRICT;

CREATE INDEX outside_tokens_access ON outside_tokens (access_id);
