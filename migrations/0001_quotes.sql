-- The last price get_quote gave in each call, so apply_discount knows what to
-- discount, and so a call can never get the discount twice.
-- One row per call and job (a caller can book a second job in the same call).
-- Money is in whole cents, never decimals: 18500 is $185.

CREATE TABLE quotes (
    conversation_id TEXT    NOT NULL,
    job             INTEGER NOT NULL DEFAULT 1,
    details         TEXT    NOT NULL,  -- what get_quote was asked, as JSON (for what-if prices)
    price_cents     INTEGER NOT NULL,
    discount_cents  INTEGER,           -- empty until apply_discount gives the discount
    quoted_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (conversation_id, job)
);
