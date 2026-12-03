# towdemo: the app

The backend for the Bruno's Towing demo, in plain Python with type hints.

| File | What it does |
|---|---|
| `app.py` | The web routes, built with FastAPI: `/` says hello, `/health` checks the database, `/after-call` receives ElevenLabs' report after each call. Secrets and the database come in through `get_env` and `get_database`, so the tests can swap them for fakes. |
| `signatures.py` | Checks that a report really comes from ElevenLabs. ElevenLabs signs each one with a secret we share (HMAC-SHA256). A report is refused if the signature doesn't match or it's more than 30 minutes old. The comparison takes the same time wherever the first difference is, so nobody can work out the signature one character at a time. |
| `database.py` | The database, behind a small interface. On Cloudflare it's D1; in the tests it's a fake that lives in memory. |
| `models.py` | The shapes of the data coming in and going out, checked by Pydantic. Anything that doesn't fit is turned away before the code uses it. |
| `__init__.py` | Marks this folder as a Python package, so the files can import each other. |
