# migrations: the database tables

The SQL that makes the tables in the database (Cloudflare D1). Each change to the tables gets its own numbered file, and each file runs only once, in order. Cloudflare remembers which ones already ran.

| File | What it makes |
|---|---|
| `0001_quotes.sql` | `quotes`: the last price get_quote gave for each job in each call, and whether the discount was given. `apply_discount` reads it, so the discount always comes off the backend's own price, and only once per call. |
| `0002_jobs.sql` | `jobs`: each job the agent saved with `save_call_details` (booked, a price the caller kept, or a call-back), with everything it saved merged into one row per call and job, and the price, the discount and exactly what was priced copied from `quotes`. The live screen will show these as job cards. |

Run them on the live database with `uv run pywrangler d1 migrations apply brunostuger-demo-db --remote`, or on your computer's copy with `--local`. The tests run the same files on Python's own SQLite (see `tests/sqlite_d1.py`).
