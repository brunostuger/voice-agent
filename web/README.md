# web

The demo page at [demo.brunostuger.com](https://demo.brunostuger.com): plain HTML, CSS and JavaScript, with no build step. Cloudflare serves these files as they are; requests that aren't a file here go to the Python code.

| File or folder | What it is |
|---|---|
| `index.html` | The page: the title, the intro and the footer. The parts that move come from `app.js`. |
| `app.js` | The page's moving parts, built with Preact: the "How to try it" card with "Suggest two places", the calls left, the Talk button and the call itself, the phone code, and the live board with the job cards. It asks for the microphone before anything else (saying no never uses up a call), runs the robot check (`robot.js`) for opening a visit and again for each call, gets a pass for one call from `/api/token`, and starts the call with ElevenLabs' library. "Call from your phone instead" runs the same robot check, gets a code from `/api/code` and shows it with the number; a new phone call on the board with that code means the code was used. A phone call that started in the last few minutes is watched too, so a reload during the call still shows the job card. A visit opened again (the ticket stopped working) drops the old visit's code, since its call would land on the old visit's board. It moves focus between Talk and Hang up (and to the code) for keyboard users, and screen readers hear each step of the call but not the ticking clock. |
| `robot.js` | Cloudflare's robot check (Turnstile), made for one action: "visit" or "call". Each check draws a fresh widget and takes it off the page once it's done, so a "Success!" box never stays behind after Cloudflare asks "Verify you are human". Turnstile and the timers come in from outside, so `tests/web/` runs it with fakes. |
| `watcher.js` | When the page asks `/api/board`: nothing until the visit is open, every 2 seconds while a call is on and for 2 minutes after it ends, every 2 seconds while a phone code works (until a minute after it runs out, or until it's used) and for 8 minutes from the start of each phone call `app.js` hands it, once when the visitor comes back to the tab, never two requests at once, at least a minute's pause after "too many requests" and a longer wait after each failure. The clock, the timers and the network come in from outside, so `tests/web/` runs it with fakes. |
| `logic.js` | The page's plain logic, with no screen or network: suggesting two places, the calls-left lines, money, a job card's words, checking a phone code from the server, spotting the phone call that used it and the phone calls that may still be on, what the code box shows after a failed request, the message for each problem, and how long to wait before asking for the board again. `tests/web/` tests it with Node. |
| `places.js` | The places "Suggest two places" picks from: about 40 well-known public places in Los Angeles County, grouped by area so a suggested tow stays local. |
| `style.css` | The look, matching brunostuger.com: dark, IBM Plex fonts, green. |
| `_headers` | Security headers Cloudflare adds to every file here: the page only runs scripts from this site, Cloudflare's robot check and Cloudflare's visitor counter, only talks to this site, ElevenLabs and that counter, can't be shown inside another site, and only it may use the microphone. |
| `.assetsignore` | Files that stay off the live site (the READMEs). |
| `favicon.ico` | The little icon in the browser tab, the same as brunostuger.com's. |
| `fonts/` | The two fonts, served from this site. |
| `vendor/` | Preact and ElevenLabs' browser library, copied from their published packages (only a first line added), with their licenses. |

The robot check's site key in `app.js` is public on purpose: it only lets this page show the check. The secret half stays on the server.
