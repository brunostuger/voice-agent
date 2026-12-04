# google_answers: Google's real answers, saved for the tests

The tests for `find_place` and `get_quote` never call Google. They replay these files instead, so they run in about a second, with no internet, no key and no cost.

Each file is exactly what Google answered once for one search, saved under the words that were searched:

- `text-search--<words>.json` is an answer from Places API (New) Text Search (businesses, landmarks, addresses and cities). For example `text-search--griffith-observatory.json`.
- `geocode--<words>.json` is an answer from the Geocoding API (corners of two streets). For example `geocode--sunset-vine.json` for "Sunset & Vine".
- `route--<points>.json` is an answer from the Routes API: the driving distance of a tow, in meters. It's saved under the points of the route, rounded to about 10 meters. For example `route--34-0739-118-2400-to-34-0083-118-4988.json` is Dodger Stadium to Santa Monica Pier: 27,782 meters.

Some of them are there on purpose to show how Google behaves:

- `geocode--sunset-and-vine.json` is a liquor store in North Carolina, and `geocode--vine-sunset.json` is just "United States". Only "Sunset & Vine" finds the corner. That's why `find_place` asks for three spellings of a corner at the same time.
- `geocode--pico-western.json` finds no corner, but `geocode--w-pico-blvd-western-ave.json` does. That's why it tries again with street types.
- `text-search--blorptastic-wigglewump-emporium.json` is a made-up name, and Google still offers two real stores. That's why `find_place` checks that the name matches before the dispatcher reads it back.

`record.py` makes these files. It runs every test search through `find_place`, and every test drive through the Routes API, against the real Google and saves each answer. Run it again only when the searches change: `uv run python tests/google_answers/record.py`, or with `--routes` for only the drives (it reads the Google key from `.env` and never saves or prints it).
