-- TASK-267.4: the browsers that get Web Push notices, and the result of the
-- notice of a machine message.
--
-- A device belongs to one login session, and a session has one device at most.
-- The end of the session deletes the row. endpoint is the address at the push
-- service of the browser. p256dh and auth are the keys of the browser, in
-- base64url. vapid_key is the public key of the app at the time of the
-- subscription: the push service refuses each other key. The export leaves the
-- rows out. handheld is 1 for a phone or tablet: only such a device can replace
-- the notice that HA sends to the phone of the person.
--
-- notice_to is JSON: the list of the receivers, or "unknown" when the app has
-- no record of them. NULL: no notice, or the send still runs.

CREATE TABLE push_devices (
    session TEXT PRIMARY KEY
        REFERENCES login_sessions (token_hash) ON DELETE CASCADE,
    id TEXT NOT NULL UNIQUE,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    vapid_key TEXT NOT NULL,
    name TEXT NOT NULL,
    handheld INTEGER NOT NULL CHECK (handheld IN (0, 1)),
    created_at TEXT NOT NULL
) STRICT;

ALTER TABLE machine_messages ADD COLUMN notice_to TEXT;
