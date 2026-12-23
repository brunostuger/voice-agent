# BSV Towing: AI dispatcher demo

[![Checks](https://github.com/brunostuger/voice-agent/actions/workflows/checks.yml/badge.svg)](https://github.com/brunostuger/voice-agent/actions/workflows/checks.yml)

**Talk to an AI dispatcher, hear a price and book a tow in about two minutes.** It's a live demo for a made-up towing company in Los Angeles County, and you can call it yourself: [brunostuger.com/voice](https://brunostuger.com/voice).

I'm [Bruno Stuger](https://brunostuger.com). I built it with Python, FastAPI, Cloudflare Workers, ElevenLabs, Twilio, Google Maps and OpenAI.

[![The demo page. On the left, how to try it and the button to talk to the dispatcher. On the right, after a call: a score of 10 out of 10 with its reasons, and the job card of a booked tow for $135.](docs/demo-page.png)](https://brunostuger.com/voice)

*Two parts of the demo page: where you start a call (left), and what you see after one (right). The call in this picture is made up.*

## Try it

1. Open [brunostuger.com/voice](https://brunostuger.com/voice) and think of two places in Los Angeles County: where the car broke down, and where it should go. "Hollywood and Highland" and "the Griffith Observatory" work.
2. Press "Talk to the dispatcher". Or press "Call from your phone instead" and dial (424) 367-1421 with the 4-digit code you get.
3. Say what happened to your car and where it should go. English and Spanish both work.
4. Say yes to the price. Your job card shows up on the page while you're still talking, and the call's score comes after you hang up.

Use a made-up name and phone number. Every call costs me real money, so there are 2 calls a day per visitor and 20 a day in all.

## How the pieces connect

![Diagram. The browser and the phone line both carry the caller's voice to the ElevenLabs voice agent. All three talk to one Python server on Cloudflare, which uses a database, Google Maps, OpenAI and Slack. The six numbered steps are explained below.](docs/diagram.svg)

1. **You ask for a call.** The server checks that you're a person and have a call left. The browser gets a pass for one call. On the phone, you type a code that works once.
2. **You talk to the agent.** It runs on ElevenLabs, which turns your speech into text, lets an AI model pick the next words and says them out loud. Your voice gets there straight from the browser, or through Twilio from a phone.
3. **The agent asks my server for help.** Where is this place? What does this tow cost? Can you book it? Each answer comes with the facts and what to say next.
4. **The server does the work.** It finds the places and the driving miles with Google Maps, works out the price itself and saves the job in the database.
5. **The job card shows up** while you're still on the call. The page asks the server for news every 2 seconds.
6. **After the call, it gets a score from 1 to 10.** The server reads the finished call. Python code looks for the dispatcher's mistakes, and an AI judge from OpenAI reads the caller's side. You see the score with every reason, and I get a short note in Slack.

The agent's voice, script and settings live in my ElevenLabs account. This repo holds everything else: the server, the page and the tests.

## What ten test calls showed

On December 22, 2026, a robot caller with a computer voice made ten calls to the real dispatcher.

| What I measured | Result |
|---|---|
| Ended the right way | 10 of 10: 7 booked, 2 turned down, 1 passed to a person |
| Time to book | 86 to 163 seconds (the middle one took 111) |
| Cost of a booked call | About 45 cents |
| Wait before it answers | Usually about 0.6 seconds, 2.2 at most. Looking up a place or a price adds 4 to 5, after it says something like "one sec" |

The calls also showed real mistakes, like asking for the car again when the caller had already described it. I measured how often three mistakes happened, fixed those, and wrote down what's left. A computer voice in a quiet room is easier to understand than a person next to a freeway, so real calls can be harder.

The scoring took a test too: 30 made-up calls whose right scores I wrote down first. On the first 20 it got 18 right, and both misses were in my code, not the AI judge. After the fixes, all 30 were right.

Every call, every mistake and every fix: [Test results](docs/test-results.md).

## Worth a look in the code

- **Exact prices.** Money is whole cents, never decimals. The tests invent 1,000 random jobs per rule and try to break the price list. ([pricing.py](src/towdemo/pricing.py), [test_pricing.py](tests/test_pricing.py))
- **One booking, even after a retry.** Saving the same job again fills in the same row, and two saves at the same moment can't erase each other. ([jobs.py](src/towdemo/jobs.py))
- **Limits that hold under pressure.** The check and the count are one database step, so 30 calls from one visitor at the same moment still get only 2 through. ([visitors.py](src/towdemo/visitors.py), [database.py](src/towdemo/database.py))
- **No silence on the line.** Every Google lookup has a stopwatch. When something is slow or fails, the agent gets a plain sentence to say. ([places.py](src/towdemo/places.py), [google.py](src/towdemo/google.py))
- **A judge that shows proof.** The AI picks its answers from a fixed list and quotes the caller. The code checks that the caller really said it, and an answer without a real quote can't take points off. ([judge.py](src/towdemo/judge.py))
- **Checks on every push.** More than 1,200 tests (the Python ones and the page's), strict types and style. The tests need no keys and no accounts. ([tests](tests/))

## Read more

- [How it works](docs/how-it-works.md): every part in detail, and why I built it that way.
- [Test results](docs/test-results.md): the ten calls and the judge's exam.
- [Security](SECURITY.md): how the demo is protected, what it keeps and for how long, and what the security review found.

## What's in this repo

| File or folder | What it is |
|---|---|
| `src/entry.py` | Where Cloudflare starts. It hands every request to the app and runs the two jobs on a timer: the sweep for calls that still need a review, and the daily clean-up. |
| `web/` | The demo page: HTML, CSS and JavaScript with no build step, the security headers, the fonts, the map's two pins and the copied browser libraries. |
| `src/towdemo/` | The app itself, in plain Python: the web routes, the place lookup with Google, the price list and the price tools, the booking and hold tools, the visitor limits and phone codes, the robot check, starting a browser call, the live board, the job card's map, the review after each call (the code checks, the AI judge, the score and the Slack message), the nightly clean-up, the signature check and the database. |
| `tests/` | The automatic tests, with a fake Google that only knows made-up places. They run without the internet. The judge's exam is here too (30 made-up calls with their right scores), and so is the robot caller that makes real test calls. `tests/web/` tests the demo page's logic with Node. |
| `docs/` | The longer explanations, the test results and the two pictures on this page. |
| `migrations/` | The SQL that makes the database tables, one numbered file per change. |
| `quote.py` | A command that prints a price, for anyone who downloads the code. No accounts needed. |
| `.github/workflows/` | The checks GitHub runs on every push: style, types and tests. |
| `wrangler.jsonc` | Cloudflare's settings: the Worker's name, web address, the demo page's folder, database, limits, the times of the sweep and the daily clean-up, and the names of its secrets. |
| `pyproject.toml` | The project's settings: the packages it needs and how the checks are set up. |
| `uv.lock` | The exact version of every package, so every computer installs the same thing. uv writes it. |
| `pylock.toml` | The exact packages that go up to Cloudflare with the app. The upload tool writes it, and a test checks it against `uv.lock`. |
| `SECURITY.md` | How the demo is protected, what it keeps, what the security review found, and how to report a problem. |
| `.python-version` | The Python version to use: 3.14, the same one Cloudflare runs. |
| `.env.example` | The names of the keys the backend needs, with no values. The real `.env` with the keys never goes to GitHub. |
| `.gitignore` | Files git never saves, such as secrets and the files the tools make on each computer. |

Each folder has its own short README with more detail.

## Run it on your computer

Try a price first. It needs [uv](https://docs.astral.sh/uv/), and no accounts or keys. You give the miles instead of asking Google:

```bash
uv run quote.py tow --miles 12.4
uv run quote.py tow --miles 30 --pickup-or-van --accident --night
uv run quote.py jump-start
```

The first one prints a $135 tow: $95 for the first 5 miles, then 8 more miles at $5. Every price in this repo is made up for the demo.

For everything else you also need Node.js.

```bash
uv sync                  # install Python 3.14 and the tools
uv run pytest            # run the tests
node --test tests/web/   # run the demo page's tests
uv run mypy              # check the types
uv run --env-file .env tests/judge_exam.py   # give the real AI judge its exam (about a cent)
uv run --env-file .env tests/robot_caller.py "simple tow"   # one real test call (a Mac, about 45 cents)
uv run pywrangler d1 migrations apply brunostuger-demo-db --local   # make the local database
uv run pywrangler dev    # run the Worker and the page locally at http://localhost:8787/voice
```

The tests and `quote.py` need no keys, and the exam needs only the OpenAI one. The robot caller only works with my own accounts, because it calls the live agent and writes to the live database. To run the Worker locally, copy `.env.example` to `.env` and fill in the keys. The robot check's key only works on brunostuger.com, so locally the page shows its "robot check didn't finish" message instead of opening a visit.

## Credits

I built it with the help of Claude Code, Anthropic's coding tool. I decided what it does, Claude Code helped design and write the code, and I can explain every part of it.
