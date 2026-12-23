# Test results

Two tests with real numbers: ten calls to the real dispatcher, and an exam for the AI that scores the calls. The [main README](../README.md) has the short version.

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
- **What failed.** Two callers were asked for something they had already said. One opened with "my white 2021 Tesla won't turn on" and was still asked for the year, the make, the color and what happened. The score missed it and gave that call a 10. Another mistake: when a caller asked one more question right after "that's it", it could say goodbye instead of answering.
- **How I found out how often.** One call can go well by luck. So I took real calls up to the moment before the mistake, and asked the live agent for its next line 20 times, with ElevenLabs' testing tool.

| The moment | Went wrong before | After the fix |
|---|---|---|
| The caller described the car, its color and the problem in the first sentence | 9 of 26 | 0 of 36 |
| The caller said "it died, but it goes into neutral" | 22 of 40 | 0 of 36 |
| After the booking: "That's it. How long will the driver take?" | 15 of 29 | 0 of 29 |

- **The fix is in what the tools tell the agent.** Its script already said "never ask again" three times. Now, right after a place is confirmed, the lookup's answer sends it back to the caller's own words, with an example. The booking tool's answer now says to answer a last question before any goodbye. Each row is two versions of the moment in different words, so a fix that only works for my example would show. Some replays never finished, and those aren't counted. I also replayed moments where it should still ask, like a caller who only said "it won't start", and it never skipped a question it needed.
- **The score sees it now.** `checks.py` takes a point off when the dispatcher asks for the car, its color or neutral after the caller said it in one of the most common English ways. What it can't read for sure, it doesn't judge.
- **What's left.** It still asked 2 of 17 Tesla owners whether the car goes into neutral, which its script says never to ask about an electric car.
- **What it doesn't prove.** A computer voice in a quiet room is easier to understand than a person next to a freeway.

## Is the judge right?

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
