# tests

The automatic tests. Run them with `uv run pytest`. They use made-up secrets and a fake database, so they finish in about a second with no internet and no accounts.

| File | What it tests |
|---|---|
| `test_signatures.py` | The ElevenLabs signature check. A real signature passes. A changed message, the wrong secret, a report that's too old or from the future, and broken headers all fail. It also checks that we sign exactly the way ElevenLabs' own code does. |
| `test_app.py` | The web routes: the hello page, the database check, and `/after-call` accepting signed reports while turning away unsigned, forged and malformed ones. |
