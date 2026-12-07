# tests/web

Tests for the demo page's plain logic (`web/logic.js`), its list of places (`web/places.js`) and when it asks for the board (`web/watcher.js`), written for Node's own test runner, so they need no packages and no browser. Run them with `node --test tests/web/`.

| File | What it tests |
|---|---|
| `logic.test.mjs` | "Suggest two places" always picks two different places from the same area and always changes the pair. The calls-left lines show only what's left. Money is whole dollars. A job card shows the price, the discount and what you pay, or "Billed to insurance" and $0. Each problem gets plain words, and a microphone problem always says no call was used. The board is asked every 2 seconds during a call and for 2 minutes after, then not at all; after "too many requests" it waits at least a minute; after failures it waits longer each time, up to 30 seconds. A call only starts with a whole pass from the server. |
| `watcher.test.mjs` | When the page asks for the board, with a fake clock, fake timers and a fake server: nothing before the visit is open; once when it opens; every 2 seconds during a call and for 2 minutes after a short call ends (not 8 minutes); at most about 8 minutes when the end never comes; nothing after the ticket stops working until the visit opens again; a minute's pause after "too many requests", even when a call starts; longer waits after failures; nothing while the tab is hidden; never two requests at once. |
