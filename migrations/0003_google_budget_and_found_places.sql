-- How many requests each call, and all calls together each day, sent to each Google
-- service. The agent's tools check it before every request (see src/towdemo/budget.py).

CREATE TABLE google_use (
    day   TEXT    NOT NULL,  -- the date in Los Angeles, like 2026-12-07 (Google's quotas start over then)
    scope TEXT    NOT NULL,  -- a call's conversation_id, or "all calls" for the whole day
    api   TEXT    NOT NULL,  -- text_search, geocode, routes or static_map
    used  INTEGER NOT NULL,  -- requests counted so far
    PRIMARY KEY (day, scope, api)
);

-- Every place find_place gave the agent in each call, so get_quote only prices places
-- that a lookup in this very call really found.

CREATE TABLE found_places (
    conversation_id TEXT    NOT NULL,
    lat             REAL    NOT NULL,
    lng             REAL    NOT NULL,
    in_area         INTEGER NOT NULL,  -- 1 if it's in Los Angeles County, where pickups must be
    found_at        TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (conversation_id, lat, lng)
);
