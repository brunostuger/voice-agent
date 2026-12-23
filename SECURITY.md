# Security

This demo is open to anyone, and every call costs real money: the voice AI, the phone line, Google's maps and the AI judge are all paid by use. It also hears whatever a caller says. So it has three things to protect: the money, the keys, and people's details.

This page says how, what stays risky on purpose, and what the security review found.

## What could go wrong, and what stops it

**Someone runs up the bill.**

- Each visitor gets 2 calls a day, an internet address 4, and the whole demo 20 a day and 300 minutes a month. A call only starts if every limit still has room, checked and written down in one database step, so 30 calls at the same moment can't slip past.
- The limit follows the money too: a call that costs more than normal for its length counts as more minutes.
- A robot check (Cloudflare Turnstile) runs for every new visitor and again for every call.
- A call ends after 5 minutes, and only 2 can run at once. ElevenLabs, the voice service, has its own limit of 20 calls a day on this agent, as a second wall.
- Google's maps have a budget for each call and for each day, counted before anything is sent.
- The phone line picks up at most 10 calls a day from one number and 100 in all. After that, callers get a busy signal, which costs nothing.

**Someone floods the server.**

- On the page's own routes, a brake turns away an address that sends too many requests in a minute.
- A giant request is cut off after 1 MB, before it can fill the server's memory. Most routes take 64 KB at most.
- Each request gets at most 1 second of computing.

**Someone pretends to be one of the services.**

- Reports from ElevenLabs and phone requests from Twilio are signed, like a wax seal on a letter. A request with a missing, wrong or changed signature is turned away. So is a report more than 30 minutes old.
- Only the voice agent can use its tools (find a place, give a price, book). Every request has to carry a secret, and without one set on the server the tools stay locked.

**Someone tries to see another visitor's calls.**

- Each visitor has a random ticket in a cookie that scripts can't read and other sites can't send. The server looks up calls and maps by that ticket only. The database keeps the ticket's fingerprint, never the ticket.
- A phone call reaches a visitor's page through a 4-digit code that works once, for 10 minutes. Guessing is slow on purpose: 3 tries a call, 9 a number, 300 a day for everyone together. The same digits aren't given out again for an hour.

**Someone talks the AI into something.**

- The agent never decides a price. The server works it out, and only for places its own lookup found in that same call. The discount can be given once.
- Business owners write their own names on Google Maps, so Google's text is cleaned before the agent reads it.
- The AI that scores a call picks answers from a fixed list and has to quote the caller's own words. The code checks that the quote was really said.
- The page shows everything as plain text, never as code.

**A key leaks.**

- No key is in this repo or in the page. They're stored as secrets on Cloudflare, and `.env.example` lists only their names. GitHub blocks a push that contains a known kind of key.
- The browser only gets a pass for one call. A used pass can't start a second one: I tested that on the live site.

**A package turns bad.**

- The upload uses the exact Python package versions the tests ran on, and a test compares the two lists. New Python packages wait a week before they're used.
- The page's libraries are copied into this repo with their fingerprints, and the tests check them.

## What's kept, and for how long

| What | How long |
|---|---|
| The job, the price, the places, the customer's name and the last 4 digits of their number | About 2 days |
| The score and its reasons, which can quote a line from the call, sometimes with a name or an address in it | 27 days |
| Phone codes, visitors' ticket fingerprints, counters | 27 days |
| That a call happened: the day, browser or phone, how many minutes | Kept, with nothing about who called |
| Internet addresses and phone numbers | Never saved. The database only holds a scrambled stand-in, for 27 days, to count calls |
| The recording and the transcript, at ElevenLabs. For phone calls, also the caller's number | 30 days, a setting on the agent |
| The short Slack message about each call: no names, no phone numbers, nothing anyone said | Stays in Slack |

Three things outside the server's reach: Twilio keeps its own log of phone calls, Cloudflare can restore the database to any minute of the last 30 days, and OpenAI reads the text of the call to grade it, with long numbers hidden when they're said in one of the usual ways, and with a request not to store it.

## Risks I accept

- **A mistyped code.** If a caller types a wrong code that happens to be another visitor's working one, the call shows up on that visitor's page: the job, the name, the last 4 digits and the score with its quotes. The line reads the code back before the call connects, so the caller can hang up.
- **The phone line can be closed for a day.** Someone who types 300 wrong codes or makes 100 calls closes it until midnight. The button on the page keeps working. The other choice was a bill with no end.
- **A stubborn person can get in everyone's way.** Only 2 calls fit at once, so one visitor can keep both lines busy for a few minutes, and someone with several internet connections can use up the day's 20 calls. Everyone else then has to wait, until midnight at worst. The cost stays inside the limits.
- **A visitor can change the settings their own browser call starts with.** Prices, places and bookings are still checked on the server. The review notices, gives no score, and tells me.

## The security review

On December 22, 2026, before linking this demo from my site, I had the whole repo reviewed with [Cloudflare's security-audit skill](https://github.com/cloudflare/security-audit-skill), run by Claude Code. 22 AI helpers took part: 4 mapped the code, 9 hunted for weak spots, 3 looked for corners the others had skipped, and 6 tried to prove the findings wrong.

They read the code and never attacked the live site, so the review can miss what only shows up when someone really tries. A review like this isn't a certificate.

**It found no way to look up another visitor's calls or to get a key.** It did find 12 weak spots. One turned out to be harmless, one is a risk I accept (someone keeping both lines busy, see above), and these 10 are fixed:

| What was weak | What happens now |
|---|---|
| A giant request was read into memory before anything checked its size | It's cut off after 1 MB |
| Phone calls that never typed a code weren't counted, but still cost money | The line picks up 10 a day from one number and 100 in all, then gives a free busy signal |
| The month's limit counted minutes, not what they cost | An expensive call counts as more minutes |
| A call the server hadn't written down itself wouldn't have counted | Every finished call counts once ElevenLabs reports it |
| One home internet line could look like several addresses | A bigger block of addresses counts as one |
| Pages of typed brackets could use up the computing time for scoring calls | They're read in a moment, and very long calls are cut |
| A call that couldn't be read could hold up the ones waiting behind it | Waiting calls are picked in random order |
| A few ways of saying a phone number, like "six hundred, twelve hundred", weren't hidden from the AI judge | The usual ways are now |
| The upload could pick up package versions nobody had tested | It uses the tested list, and a test compares them |
| The web framework's own help pages loaded scripts from another site | They're off |

I fixed four more things along the way: Cloudflare's request log no longer keeps visitors' internet addresses, jobs and places are deleted after 2 days instead of 27, a phone code's digits aren't given out again for an hour, and a site that opens the demo in a new window keeps no hold on it.

## Found a problem?

Please tell me in private, not in a public issue. Open this repo's [Security tab](https://github.com/brunostuger/voice-agent/security) and press "Report a vulnerability": only I can read it. Or write to me through the contact section of [brunostuger.com](https://brunostuger.com/#contact). Say what you did and what happened, and I'll answer you.

If you want to try something, use your own calls and made-up names only, and stop as soon as it works.
