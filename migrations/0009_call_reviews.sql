-- What happened after each call: its score from 1 to 10 with the reasons, how long it was
-- and what it cost (see src/towdemo/after_call.py). One row per call.
-- The row is written before anything paid runs, so a call that's reported twice is only
-- scored once and only posted in Slack once.
CREATE TABLE call_reviews (
    conversation_id TEXT    NOT NULL PRIMARY KEY,
    tries           INTEGER NOT NULL DEFAULT 1,  -- how many times a review of this call started
    claimed_at      TEXT    NOT NULL DEFAULT (datetime('now')),  -- when the latest one started
    finished_at     TEXT,     -- empty until the review is done
    outcome         TEXT,     -- booked, handed_off, turned_away, quoted, no_price, silent or changed
    score           INTEGER,  -- 1 to 10, or empty for a call that gets no score
    reasons         TEXT,     -- the reasons as JSON: points, words and sometimes a quote
    seconds         INTEGER,  -- how long the call lasted
    cost_cents      INTEGER   -- what it cost in whole cents: ElevenLabs, the phone line and the judge
);

-- A fingerprint of the opening values the server gave a browser call. They pass through
-- the visitor's browser, so a visitor could change them: the review compares this with
-- what ElevenLabs recorded. Empty for phone calls (the server sends those itself).
ALTER TABLE demo_calls ADD COLUMN values_key TEXT;

-- Calls from before this table was added don't get a score or a Slack message.
INSERT INTO call_reviews (conversation_id, finished_at)
    SELECT conversation_id, datetime('now') FROM demo_calls WHERE conversation_id IS NOT NULL;
