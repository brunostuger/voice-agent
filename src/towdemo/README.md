# towdemo: the app

The backend for the Bruno's Towing demo, in plain Python with type hints.

| File | What it does |
|---|---|
| `app.py` | The web routes, built with FastAPI: `/` says hello, `/health` checks the database, `/after-call` receives ElevenLabs' report after each call, and `/agent/find-place` is the voice agent's place lookup. Secrets, the database and Google come in through `get_env`, `get_database` and `get_google`, so the tests can swap them for fakes. The agent's tools only answer requests that carry the shared tool secret, and stay locked until that secret is set. |
| `places.py` | `find_place`: turns what the caller said ("Sunset and Vine", "the Costco", "Dodger Stadium") into a real place, checks that a pickup is in Los Angeles County, and writes the dispatcher's next words. Searches run at the same time when they can, and every lookup has a deadline, so the agent always gets an answer well before its 20-second limit. |
| `spoken.py` | How a place is said out loud: "2800 E Observatory Rd, Los Angeles, CA 90027" becomes "2800 East Observatory Road in Los Angeles". No state, no zip code, no suite number, and distances in words. |
| `google.py` | The two Google services `find_place` uses: Places API (New) Text Search and the Geocoding API. It turns Google's answers into simple `Place` objects. It only asks for fields from Google's cheaper "Pro" price level, and every request has its own 5-second deadline. |
| `workers_fetch.py` | How the Worker calls Google: Cloudflare's own `fetch`. It only works on Cloudflare, so the tests use a fake instead. |
| `signatures.py` | Checks that a report really comes from ElevenLabs. ElevenLabs signs each one with a secret we share (HMAC-SHA256). A report is refused if the signature doesn't match or it's more than 30 minutes old. The comparison takes the same time wherever the first difference is, so nobody can work out the signature one character at a time. |
| `database.py` | The database, behind a small interface. On Cloudflare it's D1; in the tests it's a fake that lives in memory. |
| `models.py` | The shapes of the data coming in and going out, checked by Pydantic. Anything that doesn't fit is turned away before the code uses it. |
| `__init__.py` | Marks this folder as a Python package, so the files can import each other. |
