# migrations: the database tables

The SQL that makes the tables in the database (Cloudflare D1). Each change to the tables gets its own numbered file, and each file runs only once, in order. Cloudflare remembers which ones already ran.

| File | What it makes |
|---|---|
| `0001_quotes.sql` | `quotes`: the last price get_quote gave for each job in each call, and whether the discount was given. `apply_discount` reads it, so the discount always comes off the backend's own price, and only once per call. |
| `0002_jobs.sql` | `jobs`: each job the agent saved with `save_call_details` (booked, a price the caller kept, or a call-back), with everything it saved merged into one row per call and job, and the price, the discount and exactly what was priced copied from `quotes`. The live screen will show these as job cards. |
| `0003_google_budget_and_found_places.sql` | `google_use`: how many requests each call, and all calls together each day, sent to each Google service, so the tools can stop before Google's daily quotas run out. `found_places`: every place `find_place` gave the agent in each call, so `get_quote` only prices places a lookup really found. |
| `0004_visitors_codes_and_calls.sql` | `visitors`: each visitor who passed the robot check, kept only as the fingerprint of their cookie's ticket. `phone_codes`: the 4-digit codes visitors type on the phone, each working once, for 10 minutes. `demo_calls`: every demo call that started, with who it counts against (scrambled internet address and phone number, never the real ones), so the daily and monthly limits are counts over this table. |
| `0005_calls_by_visitor.sql` | An index on `demo_calls` by visitor, so the live board, which the demo page asks for every 2 seconds, finds one visitor's calls straight away instead of reading every call. |
| `0006_phone_calls.sql` | Twilio's id for each phone call on `demo_calls`, so one phone call is counted once (and its length can be filled in from Twilio later). `code_tries`: how many codes each phone number, and all callers together, typed each day, so nobody can guess codes by calling again and again. An index so the live codes asked for from one internet address are counted quickly. |
| `0007_phone_call_codes.sql` | Which 4-digit code started each phone call on `demo_calls`, so the demo page can tell that the code it shows was the one used. A code works once, so a saved one can't start anything. |
| `0008_price_breakdown.sql` | How each price was worked out (the trip's miles, each line of the price, when the driver comes, and the route's line for the map, which a daily clean-up wipes after a week), on `quotes` and copied to `jobs` with the price, so the job card can show it. It can't be worked out again later: Google's miles and the night extra depend on when the price was asked. |

Run them on the live database with `uv run pywrangler d1 migrations apply brunostuger-demo-db --remote`, or on your computer's copy with `--local`. The tests run the same files on Python's own SQLite (see `tests/sqlite_d1.py`).
