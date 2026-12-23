-- Phone calls to the demo number: the caller types the 4-digit code from the demo page,
-- then talks to the agent (see src/towdemo/phone.py).

-- Twilio's id for a phone call (its CallSid), so one phone call is counted once and its
-- real length can be filled in later from Twilio. Empty for browser calls.
ALTER TABLE demo_calls ADD COLUMN call_sid TEXT;
CREATE UNIQUE INDEX demo_calls_by_call_sid ON demo_calls (call_sid);

-- How many codes each caller typed each day, and all callers together ("all callers"),
-- so nobody can guess codes by calling again and again. The caller is the scrambled
-- phone number, never the real one.
CREATE TABLE code_tries (
    day    TEXT    NOT NULL,  -- the date in Los Angeles, like 2026-12-21
    caller TEXT    NOT NULL,  -- the scrambled phone number, or "all callers" for the whole day
    tries  INTEGER NOT NULL,  -- codes typed so far (or calls picked up, with "answered " before the caller)
    PRIMARY KEY (day, caller)
);

-- The live codes asked for from one internet address are counted before a new code is
-- made, so one address can't hold many of the 10,000 codes at once.
CREATE INDEX phone_codes_by_address ON phone_codes (address_key);
