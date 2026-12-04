# Bruno's Towing: AI dispatcher demo

[![Checks](https://github.com/brunostuger/voice-agent/actions/workflows/checks.yml/badge.svg)](https://github.com/brunostuger/voice-agent/actions/workflows/checks.yml)

The Python backend for a live demo of my AI phone dispatcher, for a made-up towing company in Los Angeles County. It runs on Cloudflare Workers at [demo.brunostuger.com](https://demo.brunostuger.com).

## What it does today

| Route | What it does |
|---|---|
| `GET /` | Says hello and which Python version runs it. |
| `GET /health` | Checks that the database (Cloudflare D1) answers. |
| `POST /after-call` | Receives ElevenLabs' report after each call. It checks the report's signature (HMAC-SHA256 with a shared secret, at most 30 minutes old) and answers 200. A report without a valid signature gets 401. |
| `POST /agent/find-place` | The voice agent's place lookup, used mid-call. It turns "Sunset and Vine", "the Costco" or "Dodger Stadium" into a real place with Google, checks that the pickup is in Los Angeles County, and tells the agent exactly how to read it back ("Sunset Boulevard and Vine Street in Los Angeles"). Only the agent can use it: every request needs the tool secret. |

The other tools (quotes, bookings) and the live screen are being built in this repo.

## How find_place stays fast

The agent waits at most 20 seconds for a tool. Google usually answers in under half a second, but not always, so:

- **Searches run at the same time** with `asyncio.gather`. When the caller gives the pickup and the drop-off together, both are looked up at once. A corner is searched in three spellings at once ("Sunset & Vine", "Sunset and Vine", "Vine & Sunset"), because Google answers each one differently.
- **Every lookup has a stopwatch** (`asyncio.timeout`): 5 seconds per Google request, 8 seconds per lookup. If Google is too slow, the agent gets a plain "still looking" answer instead of silence.
- **The answer is never faster than 4 seconds**, on purpose, so the agent's "one sec, let me look that up" is finished first. A question like "do you cover Burbank?" is answered at once.

## How it's built

- **Python 3.14** on Cloudflare Python Workers, with FastAPI and Pydantic.
- **The logic is plain Python** in `src/towdemo/`, so it runs and gets tested on any computer. `src/entry.py` is the thin layer that connects it to Cloudflare.
- **Secrets, the database and Google come in from outside** (`get_env`, `get_database` and `get_google` in `app.py`), so the tests swap them for fakes and run without the internet. The Google tests replay real Google answers saved in `tests/google_answers/`.
- **Checks on every push:** ruff (style), mypy in strict mode (types) and pytest (tests). The badge above shows the latest result.
- **Limits:** each request gets at most 1 second of computing time.

## What's in this repo

| File or folder | What it is |
|---|---|
| `src/entry.py` | Where Cloudflare starts. It hands every request to the app. |
| `src/towdemo/` | The app itself, in plain Python: the web routes, the place lookup with Google, the signature check and the database. |
| `tests/` | The automatic tests, with Google's real answers saved for replay. They run without the internet. |
| `.github/workflows/` | The checks GitHub runs on every push: style, types and tests. |
| `wrangler.jsonc` | Cloudflare's settings: the Worker's name, web address, database, limits and the names of its secrets. |
| `pyproject.toml` | The project's settings: the packages it needs and how the checks are set up. |
| `uv.lock` | The exact version of every package, so every computer installs the same thing. uv writes it. |
| `.python-version` | The Python version to use: 3.14, the same one Cloudflare runs. |
| `.env.example` | The names of the keys the backend needs, with no values. The real `.env` with the keys never goes to GitHub. |
| `.gitignore` | Files git never saves, such as secrets and the files the tools make on each computer. |

Each folder has its own short README with more detail.

## Run it on your computer

You need [uv](https://docs.astral.sh/uv/) and Node.js.

```bash
uv sync                  # install Python 3.14 and the tools
uv run pytest            # run the tests
uv run mypy              # check the types
uv run pywrangler dev    # run the Worker locally at http://localhost:8787
```

The tests need no keys. To run the Worker locally, copy `.env.example` to `.env` and fill in the keys.

## Credits

I built it with the help of Claude Code, Anthropic's coding tool. I decided what it does, Claude Code helped design and write the code, and I can explain every part of it.
