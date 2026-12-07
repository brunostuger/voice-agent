-- The live board looks up a visitor's own calls every 2 seconds while the demo page is
-- open. This index lets the database go straight to that visitor's calls, newest first,
-- instead of reading every call ever made.
CREATE INDEX demo_calls_by_visitor ON demo_calls (visitor_id, id);
