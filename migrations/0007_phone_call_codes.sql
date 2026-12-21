-- Which code started each phone call, so the demo page can tell that its own code was
-- used (and not another code of the same visitor's). A code works once, so by the time
-- it's saved here it can't start anything. Empty for browser calls.
ALTER TABLE demo_calls ADD COLUMN code TEXT;
