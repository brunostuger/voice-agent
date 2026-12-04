# tests

The automatic tests. Run them with `uv run pytest`. They use made-up secrets, an in-memory database and saved Google answers, so they finish in about five seconds with no internet and no accounts.

| File or folder | What it tests or holds |
|---|---|
| `test_places.py` | `find_place`, with real Google answers replayed from `google_answers/`. Landmarks, addresses, chain stores, corners, cities, places outside LA County or outside California, made-up names, both places at once, and the closest open repair shop. It also tests the deadlines: a slow Google gets a plain answer in time, two lookups at the same time take as long as one, and the three spellings of a corner are asked together. |
| `test_pricing.py` | The price list and the engine. Some tests are examples ("12.4 miles is billed as 13 and costs $135"). Most are random-trip tests: Hypothesis invents 1,000 jobs per rule and checks that a longer trip never costs less, an extra never makes it cheaper, every price is whole dollars, the discount never takes off more than 10%, and the miles match exact math. |
| `test_quotes.py` | `get_quote` and `apply_discount`, with real Google Routes answers replayed and the real SQL. The questions come in the right order, places that didn't come from `find_place` are refused, pickups get the size question, RVs and trailers are turned away kindly, full coverage bills the insurance, a slow or refusing Google still gets an answer in time, a what-if price changes nothing, and the discount comes off the saved price exactly once, even when two requests arrive together. |
| `test_spoken.py` | How places are said out loud: "W Burbank Blvd" becomes "West Burbank Boulevard", suites are dropped, distances are words like "about 6 miles". |
| `test_signatures.py` | The ElevenLabs signature check. A real signature passes. A changed message, the wrong secret, a report that's too old or from the future, and broken headers all fail. It also checks that we sign exactly the way ElevenLabs' own code does. |
| `test_app.py` | The web routes: the hello page, the database check, `/after-call` accepting signed reports while turning away unsigned, forged and malformed ones, and the agent's tools (`/agent/find-place`, `/agent/quote`, `/agent/discount`) turning away any request without the tool secret. |
| `saved_google.py` | A fake Google for the tests. It answers from `google_answers/`, can pretend to be slow or to refuse, and remembers what was searched. |
| `sqlite_d1.py` | A stand-in for Cloudflare's D1 database, built on Python's own SQLite in memory. D1 is SQLite too, so the app's real SQL runs here unchanged, on the tables from `migrations/`. |
| `google_answers/` | Google's real answers, saved once. Its own README explains them. |
