-- Each job the agent saved with save_call_details: a booking, a price the caller
-- kept, or details a person calls back about.
-- One row per call and job, like quotes. Saving the same job again in the same call
-- fills in the same row, so a booking is never saved twice.
-- Money is in whole cents, never decimals: 18500 is $185.

CREATE TABLE jobs (
    conversation_id TEXT    NOT NULL,
    job             INTEGER NOT NULL DEFAULT 1,
    status          TEXT    NOT NULL,  -- booked, quote or callback (see jobs.py)
    details         TEXT    NOT NULL,  -- what the agent saved, as JSON, every save merged in
    price_cents     INTEGER,           -- the price get_quote saved for this job, never the agent's
    discount_cents  INTEGER,           -- how much the discount took off, if it was given
    priced_trip     TEXT,              -- what get_quote priced, as JSON: the places, the vehicle
    saves           INTEGER NOT NULL DEFAULT 1,  -- how many times the agent saved this job
    saved_at        TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (conversation_id, job)
);
