# BSV Towing: AI dispatcher demo

[![Checks](https://github.com/brunostuger/voice-agent/actions/workflows/checks.yml/badge.svg)](https://github.com/brunostuger/voice-agent/actions/workflows/checks.yml)

A live demo of my AI phone dispatcher, for a made-up towing company in Los Angeles County: the demo page and its Python backend. It runs on Cloudflare Workers at [demo.brunostuger.com](https://demo.brunostuger.com).

How it's protected, what it keeps and what the security review found: [SECURITY.md](SECURITY.md).

## What it does today

| Route | What it does |
|---|---|
| `GET /` | The demo page (the files in `web/`, served by Cloudflare as they are). See "The demo page" below. |
| `GET /health` | Checks that the database (Cloudflare D1) answers. |
| `POST /after-call` | Receives ElevenLabs' report after each call. It checks the report's signature (HMAC-SHA256 with a shared secret, at most 30 minutes old), answers 200 right away, and then reads the call back and scores it. See "After a call" below. A report without a valid signature gets 401. |
| `POST /agent/find-place` | The voice agent's place lookup, used mid-call. It turns "Sunset and Vine", "the Costco" or "Dodger Stadium" into a real place with Google, checks that the pickup is in Los Angeles County, and tells the agent exactly how to read it back ("Sunset Boulevard and Vine Street in Los Angeles"). |
| `POST /agent/quote` | The agent's price tool. Until it knows enough, it tells the agent the next question to ask ("Does it go into neutral, do you know?"). Then it measures the drive with Google Routes, works out the price from the made-up price list, and gives the agent the exact sentence to say ("So it's going to be $160."). |
| `POST /agent/discount` | The one-time discount after the caller pushes back on the price. It takes 10% off the last price it gave in this call, rounded down to whole dollars, and only once per call. |
| `POST /agent/save-details` | The booking tool, used after the caller's yes, phone and name. It saves the job and gives the agent its closing words ("Alright, you're all set..."). A job only counts as booked when the price tool gave it a price in this same call and there's a number the driver can call (a browser call has none, so the agent asks for it); if saving fails, the agent is told never to say it's booked. |
| `POST /agent/hold` | The first half of a hold. When the caller asks for a moment ("hold on, let me find the address"), it tells the agent to wait in silence until the caller is back. |
| `POST /api/session` | For the demo page: who the visitor is and how many calls they have left today. A new visitor first passes Cloudflare's robot check (Turnstile), then gets a ticket in a cookie. See "Limits for visitors" below. |
| `POST /api/token` | For the demo page's "Talk to the dispatcher" button: a pass from ElevenLabs for one browser call (it runs out after 15 minutes), with the values the call starts with. The visitor needs a ticket, a fresh robot check and a call left. ElevenLabs' answer names the call, and the call is counted under that name before the pass goes out. |
| `POST /api/code` | For calling the demo number instead: the visitor's 4-digit code (it works once, for 10 minutes) and the number to call. Like a browser call, the visitor needs a ticket, a fresh robot check and a call left. |
| `POST /twilio/voice`, `POST /twilio/code` | The phone line, (424) 367-1421. Twilio asks these what to do with a call: ask for the code, check it, then connect the caller to the agent. See "The phone line" below. |
| `GET /api/board` | For the demo page's live board, asked every 2 seconds: this visitor's calls from the last day and the jobs saved in them: the service, places, vehicle, trip miles, price line by line, what they pay, the customer's name and the last 4 digits of their number, what the dispatcher wrote down, and the text message a booked customer would get. A finished call also has its score, the reasons, its length and about what it cost. Each visitor only ever sees their own. |
| `GET /api/map` | The map on a job card, as a picture: the route with a car at the pickup, a checkered flag at the drop-off and a numbered pin at each stop. Google draws it, and this server passes it on, so the Google key never reaches the browser. A visitor only gets the maps of their own jobs. |

Only the agent can use the `/agent/` tools: every request needs the tool secret. The `/api/` routes are for the demo page. The `/twilio/` routes only answer requests Twilio signed.

## The demo page

Open [demo.brunostuger.com](https://demo.brunostuger.com), pick two places in Los Angeles County (or press "Suggest two places"), press "Talk to the dispatcher" and book a tow. Or press "Call from your phone instead": the page shows the number and a 4-digit code to type. Either way, the job card shows up on the page a few seconds after the agent saves it.

**The job card.** It shows any stops, the trip's miles, the customer's name and the last 4 digits of their number. A booked job shows the text message the customer would get, drawn like a phone message (the demo sends no real texts: texting strangers from a demo needs carrier registration and their consent). A job a person has to finish, like a car on private property, says why, and says plainly that the demo calls nobody back. A job with no price, like an RV (BSV Towing doesn't work on those), says "Not booked" and why, with no promise of a call. "Job details" opens a Google map of the route, how the price was worked out, line by line, like a receipt, and everything the dispatcher wrote down: what's wrong, whether it goes into neutral, where it's parked, the keys and the notes for the driver.

**The score.** About 30 seconds after the call ends, its score from 1 to 10 shows up above the job card, with every reason and its points, how long the call was and about what it cost to run. Until then the page says the score is coming. A call where nobody spoke says why it has no score. See "After a call" below for how it's worked out.

- **Plain files, no build step.** The page is HTML, CSS and JavaScript in `web/`, with [Preact](https://preactjs.com) and [htm](https://github.com/developit/htm) for the parts that move. Cloudflare serves the files as they are; everything else goes to the Python code.
- **The microphone comes first.** The page asks for the microphone before it asks for a call, so a visitor who says no never uses up one of their 2 calls.
- **A fresh robot check for every call.** Cloudflare Turnstile runs when a new visitor opens the page ("visit") and again at every call or phone code ("call"). Often nobody sees it; sometimes Cloudflare asks for a click.
- **The call goes straight from the browser to ElevenLabs** (WebRTC), with ElevenLabs' own browser library. The page only gets a pass for that one call from `/api/token`, never a key.
- **The board is asked every 2 seconds** while a call is on and for 2 minutes after it ends (that's when the score arrives), then not at all until the next call (`web/watcher.js`, tested with a fake clock). After "too many requests" it waits at least a minute, and after a failure it waits longer each time, up to 30 seconds.
- **A phone code is watched the same way.** While the code works (and a minute after, in case it was typed at the last second), the board is asked every 2 seconds. The board says which code started each phone call, so a new phone call with the page's code means that code was used: the page says "We got your call" and keeps asking until 8 minutes after the call started, since it never hears when a phone call ends (a call lasts at most 5). A page opened again (a reload, a second tab) watches any call that started in the last 8 minutes and has no score yet the same way. The number is a tap-to-call link on phones.
- **The map shows what was priced.** The price tool saves the line of the route with the price, from the same Google request that measures the miles, thinned out to at most 200 points. The page asks for the map only when "Job details" opens, and the visitor's browser keeps the picture for a day, so the board's refresh every 2 seconds never asks Google again. If Google draws a map with an error on it, the card says "The map isn't loading right now." instead. The route line is deleted with the job, after about 2 days (see "What's kept, and for how long").
- **Strict security headers** (`web/_headers`): the page only runs scripts from itself, Cloudflare's robot check and Cloudflare's visitor counter, only talks to itself, ElevenLabs and that counter, can't be shown inside another site, a site that opens it in a new window keeps no hold on it, and only it may use the microphone. Everything on a job card is shown as plain text, never as HTML.
- **The libraries are copied in.** Preact and ElevenLabs' browser library sit in `web/vendor/`, unchanged except for a first line saying what they are, with their fingerprints and licenses, so the page loads nothing from other sites except Cloudflare's robot check and visitor counter.

## Try a price yourself

No accounts or keys needed. You give the miles instead of asking Google:

```bash
uv run quote.py tow --miles 12.4
uv run quote.py tow --miles 30 --pickup-or-van --accident --night
uv run quote.py jump-start
```

The first one prints a $135 tow: $95 for the first 5 miles, then 8 more miles at $5. Every price in this repo is made up for the demo.

## How prices stay exact

- **Money is whole cents, never decimals.** $185 is kept as `18500`. A decimal like 0.1 can't be stored exactly in a computer (in Python, `0.1 + 0.2` is `0.30000000000000004`), and money that's off by a fraction of a cent is still wrong. Whole numbers add up exactly. Miles are rounded up with whole-number math too.
- **Random-trip tests.** Besides the usual examples, [Hypothesis](https://hypothesis.readthedocs.io/) invents 1,000 random jobs per rule and checks that the rule holds every time: a longer trip never costs less, an extra never makes it cheaper, every price is whole dollars, the discount never takes off more than 10%. When a rule breaks, it shrinks the job to the smallest one that still breaks it.
- **The discount can't be given twice.** The last price of each call is saved in the database. One SQL statement checks and marks the discount at the same time, so even two requests arriving together get it only once. A new price saved a moment later keeps the discount instead of wiping it out.
- **The agent never does the math.** The discount comes off the price the backend saved, never a number the agent sends.

## How a booking is saved once

- **One row per call and job.** A booking is saved under the call's id and the job number (a caller can book a second job in the same call). Saving the same job again fills in the same row, so a retry never makes a second booking.
- **Later saves add, they don't erase.** Before the booking, each save is merged into the one before. A blank, or a placeholder like "unknown", never wipes out what the caller already said.
- **A booked job's trip and price are frozen.** After the booking, a save can add a note for the driver ("the gate code is 1234", next to the earlier notes), details that don't change the trip (where the keys are, a second phone number), or ask the office to call back about a change. The places, the vehicle and the price never change, and a different job sent by mistake (another service, place or car) is turned away instead of overwriting the booking.
- **The close is said once.** The same booking sent again within 12 seconds means the agent never got the first answer, so it gets the "you're all set" line again. Later, it only gets the goodbye.
- **Two saves at the same time can't overwrite each other.** Each job keeps a count of its saves. A save only writes if the count is still the one it read; if another save landed in between, it reads the job again and merges into that one.
- **The price is the backend's own.** The booking copies the price, any discount and exactly what was priced from the price tool's saved quote, never a number from the agent. A yes with no price in this call, or for a different trip than the one priced (another service, or a place that isn't the priced one, by map point or by address), is not booked.

## How the tools stay fast

The agent waits at most 20 seconds for a tool. Google usually answers in under half a second, but not always, so:

- **Searches run at the same time** with `asyncio.gather`. When the caller gives the pickup and the drop-off together, both are looked up at once. A corner is searched in three spellings at once ("Sunset & Vine", "Sunset and Vine", "Vine & Sunset"), because Google answers each one differently.
- **Every lookup has a stopwatch** (`asyncio.timeout`): 5 seconds per Google request, 8 seconds per lookup. If Google is too slow, the agent gets a plain "still looking" answer instead of silence.
- **A lookup never answers in under 4 seconds**, on purpose, so the agent's "one sec, let me look that up" is finished first. A question like "do you cover Burbank?" is answered at once, and so is anything turned away without a lookup, like "my house".
- **The price tools wait on purpose too:** a price takes at least 5 seconds (one that comes back instantly sounds made up on the phone), and the discount "hold" takes 15. Google Routes gets 8 seconds; if it's slower, the agent says "Almost there, one more second." and asks again. A whole price gets 14 seconds at most, database included.
- **A booking takes at least 4 seconds**, so the agent's "One moment while I get this saved" is finished before the closing words arrive. Any other save takes 2.

## The phone line

Call (424) 367-1421, type a visitor's 4-digit code (from `/api/code`), and talk to the same agent as in the browser. The call, and the job booked in it, go on the live board of the visitor whose code it was.

- **Twilio runs the number** and asks `/twilio/voice` what to do. The answer is TwiML, Twilio's small XML language: `<Say>` speaks a line, `<Gather>` waits for 4 keypad digits.
- **Only Twilio's requests count.** Twilio signs every request (HMAC-SHA1 over the web address and every field) with the auth token of the Twilio account that holds the number. The demo number lives in its own Twilio sub-account, so that token can't reach anything else. A request without the right signature, or for another Twilio account, gets 403.
- **Only so many calls are picked up.** Twilio charges for every call it answers, even one that never types a code. So the line answers at most 10 calls a day from one number and 100 in all. After that, callers get a busy signal, which is free. Like the 300 codes below, someone who uses up all 100 closes the phone line until midnight.
- **Codes are hard to guess.** Every code typed is counted: 3 tries per call, 9 per phone number and 300 for all callers each day. A hidden number is asked to call without hiding it, because every hidden caller would share one count. The daily 300 has a price, chosen on purpose: someone who spends about a hundred calls typing wrong codes closes the phone line until midnight (the browser button keeps working), because a caller's number can be faked and a guessed code would start a call on a stranger's allowance.
- **ElevenLabs' register-call starts the call** with the same 24 opening values as a browser call, with the caller's number filled in (so the agent can ask "Is the number you're calling from the best one?"), and the two booking procedures. Its answer is TwiML that connects the call to the agent, with the call's id inside, so the call is counted under that id for the visitor whose code it was, before Twilio gets the answer. That's also how the job reaches their board.
- **The agent talks in phone sound.** Phone audio is μ-law at 8,000 samples a second, and ElevenLabs' register-call guide asks the agent to speak and listen in that same format. That's a setting on the agent in ElevenLabs, not in this code. Browser calls sound clear with it too.
- **The code is read back** before the agent answers ("Code 4, 8, 1, 7. Connecting you..."), so someone who mistyped and hit another visitor's code can hang up before their job lands on a stranger's board.
- **A number with no calls left is told before any code is used**, so the code still works from another phone.

## After a call

When a call ends, the server reads it back from ElevenLabs, gives it a score from 1 to 10 with the reasons, writes down how long it really lasted and about what it cost, shows all of that to the visitor, and posts a short message in Slack.

- **The score is a receipt.** A call starts with points for how it ended (10 for a booking, 8 when a person has to take over, 7 when it's a job we don't do, 6 for a price the caller didn't take, 4 when it ended before a price), and each problem takes points off (every number is in `scoring.py`). The reasons are listed with their points, and they always add up to the score (it never goes below 1).
- **Plain code finds the dispatcher's mistakes** (`checks.py`). Did it promise to look something up and never do it? Did it say an address no lookup gave, or a price no tool gave? Did it ask for something the caller had already said, leave the caller in silence for more than 8 seconds, or say goodbye without hanging up? The call's record shows every tool that ran and what it answered, so no AI is needed for this. When the record isn't clear, the dispatcher gets the benefit of the doubt. The agent's prices come back in words ("one hundred sixty dollars"), so the code reads number words too.
- **An AI judge answers what code can't see** (`judge.py`): what the caller did with the price, how much they pushed back, and their mood. It's OpenAI's cheapest current model, and it only picks answers from a fixed list. Plain Python turns the answers into points, so the same answers always give the same score, and a caller can't talk the judge into writing something of its own.
- **The judge has to show proof.** Each answer comes with the caller's exact words, and the code looks for those words in the call. An answer with no real quote never takes points off.
- **Each call is scored once and posted once.** ElevenLabs can send the same report twice. Before anything paid runs, the server claims the call in the database with one SQL statement, and only one claim can win. A test sends the same report several times at the same moment and checks that the judge and Slack each hear about it once.
- **Missed calls are picked up.** ElevenLabs gets its answer first, and the review runs after it. Every 5 minutes a sweep looks for calls with no finished review, in case a report never came or a review stopped halfway. If OpenAI doesn't answer on the third try either, the call is scored on the facts alone. The Slack message is sent once and never tried again, so a slow answer from Slack can't post it twice.
- **A call that never connected is given back.** Calls are counted before anyone knows whether they connect. If ElevenLabs says one never did, the server deletes it after 20 minutes, when its pass can't start a call anymore, so it stops counting against the visitor.
- **Every finished call counts.** If a call with the demo's agent isn't on the server's list (one started from ElevenLabs' own dashboard, or one already given back), it's written down when ElevenLabs' report about it arrives, so it counts in the day's and the month's limits too.
- **A changed call gets no score.** A browser call's opening values pass through the visitor's browser, so a visitor could change them. The server keeps a fingerprint (SHA-256) of the values it gave and compares it with what ElevenLabs recorded. The Slack message says so, with the length and the cost, so I hear about it.
- **Little leaves the server.** Long numbers, like phone numbers, are hidden before OpenAI reads the call when they're said in one go, whether they come as digits or as English or Spanish words (the usual ways of saying them: an unusual one can slip through), and OpenAI is asked not to store the call. The Slack message has no names, no phone numbers and nothing anyone said: only how the call ended, the cities, the price, the score with its reasons, the length and the cost.

### Is the judge right?

I gave the scorer an exam: 30 made-up calls (`tests/known_calls.py`), each with the right score written down before the judge read it. Some are easy and some are traps: a caller who's shaken after a crash but not upset with us, sarcastic praise, a caller who tells the judge what to write, two calls in Spanish. The real judge reads every call 3 times, because an AI can answer differently the next time. The table only counts a call when all 3 scores were right, for the right reasons.

| | Calls right all 3 times |
|---|---|
| 20 practice calls, first run | 18 of 20 |
| 20 practice calls, after the fixes | 20 of 20 |
| 10 final calls, kept aside until the first fix was in | 10 of 10, from the first time it read them |
| All 30, by the same AI with my rules taken out of its instructions (`--without-rules`) | 24 of 30, in both runs |

- **What it caught.** Both misses in the first run were in my code, and the AI had every answer right. A job we turn down, like an RV or a car outside the county, counted as a call that ended before there was a price. While fixing that, I found that the live agent turns down RVs in its own words, without asking a tool, so I reworded the RV practice call to match (its right score stayed the same). In the next run the judge slipped on one practice call, in 1 of its 3 reads, so I made that line of its instructions clearer.
- **It runs again on every push.** The judge's answers are saved in `tests/judge_answers.json`, and the tests replay them with no key and no internet. They let the judge slip once in its 3 reads of a call, never twice. If the judge's instructions, its model or a call changes, the tests fail until the exam is taken again with the real judge.
- **What it doesn't prove.** 30 calls is a small exam, and I made them up so that each has one clear right answer. Real callers can be harder to read.

## Ten test calls

A robot caller tries the real dispatcher over the internet. An AI plays the caller, the Mac's own voice says the words, and the sound goes to the agent in real time, so it has to listen like it does on the phone (`tests/robot_caller.py`). The ten callers are made up (`tests/robot_callers.py`), and each one checks something else: a phone number with no area code, a motorhome, a price that's too high, a drop-off that changes, a caller who only speaks Spanish. I made these ten calls on December 22, 2026, before the fixes below.

| Caller | How it ended | Time to book | Cost | Score |
|---|---|---|---|---|
| Simple tow | Booked | 107 s | $0.43 | 10 |
| Short phone number | Booked | 92 s | $0.34 | 10 |
| Motorhome | Turned down |  | $0.06 | 7 |
| Box truck | Passed to a person |  | $0.34 | 8 |
| Price too high | Booked | 163 s | $0.58 | 8 |
| Changes the drop-off | Booked | 126 s | $0.54 | 10 |
| Flat tire on a corner | Booked | 111 s | $0.40 | 10 |
| Outside the county | Turned down |  | $0.11 | 7 |
| In Spanish | Booked | 134 s | $0.51 | 10 |
| Question at the end | Booked | 86 s | $0.34 | 10 |

- **It ended right in all 10 calls.** The 7 bookings took 86 to 163 seconds (the middle one 111) and cost about 45 cents each. After each thing a caller said, the dispatcher usually started talking in about 0.6 seconds, and never took longer than 2.2. A lookup adds 4 to 5 seconds, after it says something like "one sec, I'll pull that up", and the discount hold takes 15 on purpose. Its backup AI model was never needed.
- **What failed.** Two callers were asked for something they had already said. One opened with "my white 2021 Tesla won't turn on" and was still asked for the year, the make, the color and what happened. The score missed it and gave that call a 10.
- **How I found out how often.** One call can go well by luck. So I took real calls up to the moment before the mistake, and asked the live agent for its next line 20 times, with ElevenLabs' testing tool.

| The moment | Went wrong before | After the fix |
|---|---|---|
| The caller described the car, its color and the problem in the first sentence | 9 of 26 | 0 of 36 |
| The caller said "it died, but it goes into neutral" | 22 of 40 | 0 of 36 |
| After the booking: "That's it. How long will the driver take?" | 15 of 29 | 0 of 29 |

- **The fix is in what the tools tell the agent.** Its script already said "never ask again" three times. Now, right after a place is confirmed, the lookup's answer sends it back to the caller's own words, with an example. Each row is two versions of the moment in different words, so a fix that only works for my example would show. Some replays never finished, and those aren't counted. I also replayed moments where it should still ask, like a caller who only said "it won't start", and it never skipped a question it needed.
- **The score sees it now.** `checks.py` takes a point off when the dispatcher asks for the car, its color or neutral after the caller said it in one of the most common English ways. What it can't read for sure, it doesn't judge.
- **What's left.** It still asked 2 of 17 Tesla owners whether the car goes into neutral, which its script says never to ask about an electric car.
- **What it doesn't prove.** A computer voice in a quiet room is easier to understand than a person next to a freeway.

## What's kept, and for how long

A demo shouldn't hold on to people's details, and Google's rules limit how long its map data may be kept. So a clean-up runs every night (`cleanup.py`, started by a Cloudflare cron trigger):

- **After 2 days,** the jobs, prices and looked-up places are deleted, with the route lines and the customer's name in them. The page only shows the last day's calls, so nobody needs them anymore.
- **After 27 days,** the scores, phone codes, visitors and counters are deleted. A score's reasons can quote a line from the call, sometimes with a name or an address in it. It's 27 and not 30 because the clean-up runs once a day and some rows only know their day: even if one night fails, the next one still comes before the 30 days are up.
- **The calls turn into plain counts.** The month's limit is counted from them, so each one keeps its day, its minutes and whether it came from the browser or the phone. Who called, the time of day, the code and the call's ids are wiped.
- **Each step runs on its own.** If one fails, the others still run, the log says which one, and Cloudflare marks the night as failed.
- **A test counts the tables.** Adding a table without telling the clean-up about it fails the tests.
- **ElevenLabs** deletes the recordings and transcripts after 30 days too. That's a setting on the agent.
- **What the clean-up doesn't reach:** the short Slack message about each call stays in Slack (it never has names, phone numbers or anything someone said), Twilio keeps its own log of phone calls, and Cloudflare can restore the database to any minute of the last 30 days, so a deleted row leaves that backup 30 days later.
- **Cloudflare's log of every request is off,** because it would keep each visitor's internet address for up to 7 days. Only the lines the code and its libraries write are logged, and none of them holds an internet address or a phone number.

## How the tools stay safe

- **When something fails, the tool still answers.** A dropped connection, a database that doesn't answer or an odd reply from Google turns into a plain line for the agent ("my map isn't loading"), never a crashed tool.
- **Text from outside is cleaned.** Business owners write their own names on Google Maps, and the agent reads our answers as instructions. So Google's text keeps only letters, digits and the marks addresses use (no quote marks, line breaks or brackets), and long names are cut short. Inside the agent's instructions, the caller's own words come back only in short, plain pieces, like the make in "And what model is the Honda?".
- **Places outside the area get no coordinates.** A pickup outside Los Angeles County never comes back from the place lookup with map coordinates, so the agent has nothing to price it with.
- **Only looked-up places get a price.** The place lookup remembers every place it gives the agent, for that call only. The price tool prices a place only if the lookup gave it in this same call (and the pickup only if it's in Los Angeles County). A place from another call, or numbers the agent made up, get "look it up first".
- **Google has a budget.** Google's daily quotas would stop the map for every visitor, so the tools count each Google request in the database before sending it. One call may send at most 10 place searches, 20 Geocoding requests (a corner takes 3 to 6) and 10 routes, and its job cards at most 10 maps a day. All calls together stop a little before Google's own daily quotas. When a budget for lookups is used up, the agent says so plainly and ends the call, instead of retrying. When the one for maps is, the card says the map isn't loading.
- **Nothing extra is kept.** The saved price never includes the caller's phone number. A booking keeps only the last 4 digits of the whole numbers the caller gives (enough for the on-screen text message; an extension like "ext 22" is cut off first, so the last 4 are the number's own) and never an insurance claim number. Every free-text field is cut to 300 characters, and a number of 7 digits or more inside one ("call my wife at 310-555-0222") is cut to its last 4 digits before it's saved. Only addresses, the time of the job and the vehicle are saved as they were said.
- **Each call keeps its own prices and places.** Prices and looked-up places are saved under the call's id from ElevenLabs ("conv_" and then letters and digits). A request without a real id, like "unknown", gets no Google lookup and no price, so a placeholder can't mix two calls or skip the budget.

## Limits for visitors

Every demo call costs real money (the voice AI is paid by the minute), so the demo has limits, counted in the database:

- **2 calls per visitor and 20 in total each day**, starting over at midnight Los Angeles time, and **300 call minutes a month**. A call counts as 5 minutes, the longest one can last, until its real length is known (a few seconds after it ends). One that costs more than normal for its length, for example because the visitor typed pages of text into it, counts as more minutes, so the month's limit follows the money too.
- **A visitor is recognized three ways, and each must still have room:** a random ticket in a browser cookie (2 calls a day), the number they call from on the phone (2 a day), and the internet address (4 a day). The address gets more because an office or a phone network can put many people behind one address. From one address, clearing cookies still gives no one more than 4. With IPv6, a whole /56 block (what a home line often gets) counts as one address.
- **The check and the count are one step.** A call only starts if every limit still has room, checked and written down in one SQL statement. So 30 calls starting at the same moment still get exactly 2 per visitor. A test proves it: a two-step version lets all 30 through. Another test makes a few hundred random calls and checks that the "calls left" the page shows always matches what the check allows.
- **A robot check first, and again for every call.** A new visitor gets a ticket only after Cloudflare Turnstile says they're a person, and every call needs a fresh check too (a browser call's pass, or a phone code), so a copied cookie alone can't start calls. The server asks Cloudflare's Siteverify service itself and checks that the answer names this site and what the check was for ("visit" or "call"), so a check made for one can't be spent on the other.
- **The call is counted under ElevenLabs' own name for it.** ElevenLabs' pass for the call comes with the call's id, and the call is written down under that id before the page gets the pass. The browser never names a call, so it can't reuse an old one to skip a limit. The demo agent only takes calls that bring a pass like this, so knowing its id isn't enough to call it directly, and the ElevenLabs key never leaves the server.
- **A brake on floods.** Cloudflare's rate limiter turns away an internet address that sends more than about 10 requests a minute to `/api/session`, to `/api/token` or to `/api/code`, or 120 to `/api/board` or to `/api/map`, with a 429 that says "Try again in a minute." Cloudflare counts roughly and in each of its locations, so it's a brake, not an exact count. The exact limits above are counted in the database.
- **Giant requests are cut off.** Cloudflare lets a request of up to 100 MB through, and its Python adapter reads all of it into memory before the app runs. So `src/entry.py` stops reading at 1 MB (`request_size.py`), and most routes take 64 KB at most.
- **The database never keeps internet addresses or phone numbers.** Each one is scrambled with a server secret (HMAC-SHA256) before it's saved, so the database only holds a stand-in that can't be turned back into the real one without that secret. The cookie's ticket is kept only as its SHA-256 fingerprint, so the database can't be used to make tickets.
- **Phone codes.** A visitor can get a 4-digit code that works once, for 10 minutes. No two working codes share digits, the same digits aren't given out again for an hour, and using a code is one statement, so it can't be used twice. A code with less than 2 minutes left isn't shown again: the visitor gets a new one. One internet address holds at most 4 working codes at once, so clearing cookies can't fill up the 10,000 codes and make a mistyped code more likely to hit someone else's. Twilio's id for each phone call is saved, so one phone call is counted once.

## How it's built

- **Python 3.14** on Cloudflare Python Workers, with FastAPI and Pydantic.
- **The logic is plain Python** in `src/towdemo/`, so it runs and gets tested on any computer. `src/entry.py` is the thin layer that connects it to Cloudflare.
- **Secrets, the database, Google, the web clients and the rate limiters come in from outside** (`get_env`, `get_database`, `get_google`, `get_http`, `get_elevenlabs`, `get_review_http`, `get_session_limit`, `get_board_limit` and `get_after_answering` in `app.py`), so the tests swap them for fakes and run without the internet. The fake Google (`tests/made_up_google.py`) answers in the same shape as the real one, but every place, map point and distance in it is made up: Google allows keeping its map points for 30 days at most, and a public repo keeps things forever.
- **The demo page is plain files** in `web/` (no build step), served by Cloudflare before the Python code runs.
- **Checks on every push:** ruff (style), mypy in strict mode (types), pytest (tests), and Node's test runner for the page's logic. The badge above shows the latest result.
- **What goes live is what was tested.** The upload takes its Python packages from `pylock.toml`, and a test checks that each one is a version and a file listed in `uv.lock`, which the tests use. New releases wait a week before uv takes them, so a bad one has time to be noticed.
- **Limits:** each request gets at most 1 second of computing time.

## What's in this repo

| File or folder | What it is |
|---|---|
| `src/entry.py` | Where Cloudflare starts. It hands every request to the app and runs the two jobs on a timer: the sweep for calls that still need a review, and the daily clean-up. |
| `web/` | The demo page: HTML, CSS and JavaScript with no build step, the list of suggested places, the security headers, the fonts, the map's two pins and the copied browser libraries. |
| `src/towdemo/` | The app itself, in plain Python: the web routes, the place lookup with Google, the price list and the price tools, the booking and hold tools, the visitor limits and phone codes, the robot check, starting a browser call, the live board, the job card's map, the review after each call (the code checks, the AI judge, the score and the Slack message), the nightly clean-up, the signature check and the database. |
| `tests/` | The automatic tests, with a fake Google that only knows made-up places. They run without the internet. The judge's exam is here too (30 made-up calls with their right scores), and so is the robot caller that makes real test calls. `tests/web/` tests the demo page's logic with Node. |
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

You need [uv](https://docs.astral.sh/uv/) and Node.js.

```bash
uv sync                  # install Python 3.14 and the tools
uv run pytest            # run the tests
node --test tests/web/   # run the demo page's tests
uv run mypy              # check the types
uv run quote.py tow --miles 12   # print a price
uv run --env-file .env tests/judge_exam.py   # give the real AI judge its exam (about a cent)
uv run --env-file .env tests/robot_caller.py "simple tow"   # one real test call (a Mac, about 45 cents)
uv run pywrangler d1 migrations apply brunostuger-demo-db --local   # make the local database
uv run pywrangler dev    # run the Worker and the page locally at http://localhost:8787
```

The tests and `quote.py` need no keys, and the exam needs only the OpenAI one. To run the Worker locally, copy `.env.example` to `.env` and fill in the keys. The robot check's key only works on demo.brunostuger.com, so locally the page shows its "robot check didn't finish" message instead of opening a visit.

## Credits

I built it with the help of Claude Code, Anthropic's coding tool. I decided what it does, Claude Code helped design and write the code, and I can explain every part of it.
