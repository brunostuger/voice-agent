-- The demo's front door: visitors, their phone codes, and every demo call that started,
-- so each visitor gets at most 2 calls a day and the whole demo at most 20 a day and
-- 300 minutes a month (see src/towdemo/visitors.py).
-- Internet addresses and phone numbers are never kept: only a scrambled stand-in
-- (a keyed hash) that can't be turned back into the real one without the server's secret.

-- Each visitor who passed the robot check. Their browser keeps a random ticket in a cookie;
-- only its SHA-256 fingerprint is kept here, so this table can't be used to make tickets.
CREATE TABLE visitors (
    id      TEXT NOT NULL PRIMARY KEY,  -- the SHA-256 fingerprint of the cookie's ticket
    made_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- The 4-digit codes visitors type on the phone. Each one works once, for 10 minutes.
CREATE TABLE phone_codes (
    id          INTEGER PRIMARY KEY,
    code        TEXT NOT NULL,  -- 4 digits; the same digits can come back an hour after the code was made
    visitor_id  TEXT NOT NULL,  -- who asked for it
    address_key TEXT NOT NULL,  -- the scrambled internet address it was asked from
    made_at     TEXT NOT NULL DEFAULT (datetime('now')),
    expires_at  TEXT NOT NULL,
    used_at     TEXT            -- empty until the code is used
);

CREATE INDEX phone_codes_by_code ON phone_codes (code);
CREATE INDEX phone_codes_by_visitor ON phone_codes (visitor_id);

-- Every demo call that started. The limits are counts over this table.
CREATE TABLE demo_calls (
    id              INTEGER PRIMARY KEY,
    conversation_id TEXT UNIQUE,    -- ElevenLabs' call id, once it's known (a call is counted once)
    visitor_id      TEXT NOT NULL,
    address_key     TEXT NOT NULL,  -- the scrambled internet address the call (or its code) came from
    phone_key       TEXT,           -- the scrambled caller number, for phone calls
    way             TEXT NOT NULL,  -- browser or phone
    day             TEXT NOT NULL,  -- the date in Los Angeles, like 2026-12-07
    month           TEXT NOT NULL,  -- the month in Los Angeles, like 2026-12
    minutes         INTEGER,        -- how many minutes it counts for in the month's limit, once it's over
    started_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX demo_calls_by_day ON demo_calls (day);
CREATE INDEX demo_calls_by_month ON demo_calls (month);
