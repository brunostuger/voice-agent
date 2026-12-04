# tests

The automatic tests. Run them with `uv run pytest`. They use made-up secrets, a fake database and saved Google answers, so they finish in about two seconds with no internet and no accounts.

| File or folder | What it tests or holds |
|---|---|
| `test_places.py` | `find_place`, with real Google answers replayed from `google_answers/`. Landmarks, addresses, chain stores, corners, cities, places outside LA County or outside California, made-up names, both places at once, and the closest open repair shop. It also tests the deadlines: a slow Google gets a plain answer in time, two lookups at the same time take as long as one, and the three spellings of a corner are asked together. |
| `test_spoken.py` | How places are said out loud: "W Burbank Blvd" becomes "West Burbank Boulevard", suites are dropped, distances are words like "about 6 miles". |
| `test_signatures.py` | The ElevenLabs signature check. A real signature passes. A changed message, the wrong secret, a report that's too old or from the future, and broken headers all fail. It also checks that we sign exactly the way ElevenLabs' own code does. |
| `test_app.py` | The web routes: the hello page, the database check, `/after-call` accepting signed reports while turning away unsigned, forged and malformed ones, and `/agent/find-place` turning away any request without the tool secret. |
| `saved_google.py` | A fake Google for the tests. It answers from `google_answers/`, can pretend to be slow or to refuse, and remembers what was searched. |
| `google_answers/` | Google's real answers, saved once. Its own README explains them. |
