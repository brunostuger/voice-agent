// Tests for the demo page's plain logic (web/logic.js) and its list of places (web/places.js).
// Run them with: node --test tests/web/
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  AFTER_CALL_MS,
  LATE_SCORE_MS,
  LONGEST_WATCH_MS,
  SCORE_COMING,
  callReview,
  scoreAnnouncement,
  scoreKeys,
  scoreWait,
  FAST_POLL_MS,
  LONGEST_BACKOFF_MS,
  MAYBE_ON_MS,
  TOO_MANY_CODES,
  callHeading,
  callPass,
  callTime,
  callsLeftFrom,
  callsLeftLines,
  CODE_USED_SAID,
  canCall,
  clock,
  codeAfterProblem,
  codeCall,
  endedText,
  failedCallText,
  jobAnnouncement,
  jobCard,
  microphoneProblem,
  money,
  nextPoll,
  noCallsReason,
  phoneCallIds,
  boardNews,
  phoneCode,
  pickPair,
  problemText,
  recentCalls,
  retryAfter,
} from "../../web/logic.js";
import { AREAS } from "../../web/places.js";

test("a suggested pair is two different places from the same area", () => {
  for (let i = 0; i < 500; i += 1) {
    const pair = pickPair(AREAS);
    const area = AREAS.find((item) => item.area === pair.area);
    assert.ok(area.places.includes(pair.pickup));
    assert.ok(area.places.includes(pair.dropoff));
    assert.notEqual(pair.pickup, pair.dropoff);
  }
});

test("pressing Suggest always changes the pair", () => {
  let last = pickPair(AREAS);
  for (let i = 0; i < 200; i += 1) {
    const next = pickPair(AREAS, Math.random, last);
    assert.ok(next.pickup !== last.pickup || next.dropoff !== last.dropoff);
    last = next;
  }
});

test("every pair can come up, from the first to the last", () => {
  const first = pickPair(AREAS, () => 0);
  const last = pickPair(AREAS, () => 0.999999999);
  assert.notDeepEqual(first, last);
  assert.ok(last.pickup && last.dropoff);
});

test("the places list has about 40 places, each area at least 2, none repeated", () => {
  const all = AREAS.flatMap((area) => area.places);
  assert.ok(all.length >= 35 && all.length <= 50, `${all.length} places`);
  assert.equal(new Set(all.map((place) => place.toLowerCase())).size, all.length);
  for (const area of AREAS) assert.ok(area.places.length >= 2, area.area);
});

test("no suggested place is somewhere a stranger lives, or outside the county", () => {
  const all = AREAS.flatMap((area) => area.places).join(" | ").toLowerCase();
  for (const word of ["home", "house", "apartment", "anaheim", "disneyland", "orange county"]) {
    assert.ok(!all.includes(word), word);
  }
});

test("the calls-left lines show what's left, never what's used", () => {
  assert.deepEqual(callsLeftLines({ yours: 1, demo: 18 }), {
    yours: "1 of your 2 calls left today",
    demo: "18 demo calls left today",
  });
  assert.equal(callsLeftLines({ yours: 2, demo: 1 }).demo, "1 demo call left today");
  assert.equal(callsLeftLines({ yours: 0, demo: 0 }).yours, "0 of your 2 calls left today");
  assert.equal(callsLeftLines({ yours: 3, demo: 5 }).yours, "3 calls left for you today");
});

test("the Talk button only works with a call left for the visitor and the demo", () => {
  assert.equal(canCall(null), false);
  assert.equal(canCall({ yours: 1, demo: 1 }), true);
  assert.equal(canCall({ yours: 0, demo: 5 }), false);
  assert.equal(canCall({ yours: 2, demo: 0 }), false);
  assert.equal(noCallsReason({ yours: 1, demo: 1 }), "");
  assert.match(noCallsReason({ yours: 0, demo: 5 }), /No calls left for you today/);
  assert.match(noCallsReason({ yours: 2, demo: 0 }), /resting/);
  assert.equal(noCallsReason(null), "");
});

test("money is whole dollars unless there are cents", () => {
  assert.equal(money(16000), "$160");
  assert.equal(money(0), "$0");
  assert.equal(money(16050), "$160.50");
  assert.equal(money(123400), "$1,234");
});

test("a booked tow with a discount shows the price, the discount and what you pay", () => {
  const card = jobCard({
    job: 1,
    status: "booked",
    service: "Tow",
    pickup: "Dodger Stadium",
    dropoff: "Santa Monica Pier",
    vehicle: "Gray 2015 Honda Civic",
    price_cents: 16000,
    discount_cents: 1600,
    you_pay_cents: 14400,
    insurance_pays: false,
  });
  assert.equal(card.status, "Booked");
  assert.equal(card.booked, true);
  assert.equal(card.title, "Tow");
  assert.deepEqual(
    card.lines.map((line) => line.label),
    ["Pickup", "Drop-off", "Vehicle"],
  );
  assert.deepEqual(card.prices, [
    { label: "Price", text: "$160" },
    { label: "Discount", text: "−$16" },
    { label: "You pay", text: "$144", main: true },
  ]);
});

test("when insurance pays, the card says so and shows no discount", () => {
  const card = jobCard({
    job: 1,
    status: "booked",
    service: "Accident",
    pickup: "Sunset and Vine",
    dropoff: "Griffith Observatory",
    price_cents: 20000,
    discount_cents: 2000,
    you_pay_cents: 0,
    insurance_pays: true,
  });
  assert.deepEqual(card.prices, [
    { label: "Billed to insurance", text: "$200" },
    { label: "You pay", text: "$0", main: true },
  ]);
});

test("roadside help has no drop-off, and a job with no price has no price lines", () => {
  const jump = jobCard({ job: 1, status: "quote", service: "Jump Start", pickup: "The Grove", price_cents: 6500, you_pay_cents: 6500 });
  assert.equal(jump.status, "Price given");
  assert.deepEqual(jump.lines.map((line) => line.label), ["Pickup"]);
  const back = jobCard({ job: 2, status: "callback", service: "Tow", pickup: "Union Station" });
  assert.equal(back.status, "Not booked");
  assert.deepEqual(back.prices, []);
  assert.equal(back.details, null);
});

const BOOKED_TOW = {
  job: 1,
  status: "booked",
  service: "Tow",
  pickup: "Dodger Stadium",
  dropoff: "Santa Monica Pier",
  vehicle: "2015 Honda Civic, gray",
  price_cents: 16000,
  discount_cents: 1600,
  you_pay_cents: 14400,
  insurance_pays: false,
  trip_miles: 17.8,
  billed_miles: 18,
  price_lines: [
    { label: "Tow, first 5 miles included", cents: 9500 },
    { label: "13 more miles at $5 a mile", cents: 6500 },
  ],
  customer: "Pat Example",
  phone_last4: "0147",
  noted: [
    { label: "Goes into neutral", text: "Yes" },
    { label: "Keys", text: "" },
  ],
  text_message: { to_last4: "0147", text: "BSV Towing: Hi Pat, your tow is booked." },
  handoff: null,
  change_asked: false,
};

test("a card shows the trip's miles and the customer with only the last 4 digits", () => {
  const card = jobCard(BOOKED_TOW);
  assert.deepEqual(card.lines.slice(2), [
    { label: "Trip", text: "17.8 miles by road" },
    { label: "Vehicle", text: "2015 Honda Civic, gray" },
    { label: "Customer", text: "Pat Example, phone ending in 0147" },
  ]);
  const noName = jobCard({ ...BOOKED_TOW, customer: null, trip_miles: null });
  assert.deepEqual(noName.lines.at(-1), { label: "Customer", text: "Phone ending in 0147" });
  assert.ok(!noName.lines.some((line) => line.label === "Trip"));
  const wholeNumber = jobCard({ ...BOOKED_TOW, phone_last4: "3105550147" });
  assert.deepEqual(wholeNumber.lines.at(-1), { label: "Customer", text: "Pat Example" });
});

test("the job details show the price line by line, like a receipt", () => {
  const { details } = jobCard(BOOKED_TOW);
  assert.deepEqual(details.breakdown, [
    { label: "Tow, first 5 miles included", text: "$95" },
    { label: "13 more miles at $5 a mile", text: "$65" },
    { label: "Price", text: "$160", sum: true },
    { label: "Discount", text: "−$16", sum: false },
    { label: "You pay", text: "$144", main: true, sum: false },
  ]);
  assert.equal(details.milesNote, "Every started mile counts, so 17.8 miles are billed as 18.");
  assert.deepEqual(details.noted, [{ label: "Goes into neutral", text: "Yes" }]); // empty facts left out
  const even = jobCard({ ...BOOKED_TOW, trip_miles: 18, billed_miles: 18 });
  assert.equal(even.details.milesNote, "");
});

test("a tow's map says where the route goes and what the pins mean", () => {
  const url = "/api/map?call=conv_1&job=1&v=abc";
  const tow = { ...BOOKED_TOW, stops: [], map: { url, has_route: true } };
  assert.deepEqual(jobCard(tow).details.map, {
    url,
    title: "The route",
    alt: `Map of the route from ${tow.pickup} to ${tow.dropoff}.`,
    key: "The car marks the pickup, the checkered flag the drop-off.",
  });
  const one = jobCard({ ...tow, stops: ["Pico and Western"] }).details.map;
  assert.match(one.alt, /, with 1 stop on the way\.$/);
  assert.match(one.key, /Numbered pins are the stops\.$/);
  assert.match(jobCard({ ...tow, stops: ["A", "B"] }).details.map.alt, /, with 2 stops on the way\.$/);
});

test("roadside help's map shows only the car", () => {
  const job = { job: 1, status: "booked", service: "Jump Start", pickup: "Dodger Stadium", map: { url: "/api/map?call=c&job=1", has_route: false } };
  assert.deepEqual(jobCard(job).details.map, {
    url: "/api/map?call=c&job=1",
    title: "Where the car is",
    alt: "Map of the pickup: Dodger Stadium.",
    key: "The car marks the pickup.",
  });
});

test("only a picture from our own server is ever a map", () => {
  for (const map of [null, undefined, {}, { url: 5 }, { url: "https://example.com/api/map?x" }, { url: "//example.com" }]) {
    assert.equal(jobCard({ ...BOOKED_TOW, map }).details.map, null);
  }
});

test("a job with nothing to add has no job details", () => {
  const card = jobCard({ ...BOOKED_TOW, price_lines: null, noted: [] });
  assert.equal(card.details, null);
  const odd = jobCard({ ...BOOKED_TOW, price_lines: [{ label: "Tow", cents: "95" }], noted: "nope" });
  assert.equal(odd.details, null);
});

test("only a booked job shows the text message, addressed by its last 4 digits", () => {
  assert.deepEqual(jobCard(BOOKED_TOW).textMessage, {
    to: "To the phone ending in 0147",
    text: "BSV Towing: Hi Pat, your tow is booked.",
  });
  const noNumber = jobCard({ ...BOOKED_TOW, text_message: { to_last4: null, text: "Hi" } });
  assert.equal(noNumber.textMessage.to, "To the customer's phone");
  assert.equal(jobCard({ ...BOOKED_TOW, status: "quote" }).textMessage, null);
  assert.equal(jobCard({ ...BOOKED_TOW, text_message: { text: "" } }).textMessage, null);
});

test("a handed-off job says why, and says honestly that nobody calls", () => {
  const back = jobCard({
    job: 1,
    status: "callback",
    service: "Tow",
    pickup: "Sunset and Vine",
    customer: "Pat",
    phone_last4: "0147",
    handoff: "The car is on private property, so a person sets up the tow.",
  });
  assert.deepEqual(back.handoff, {
    title: "Passed to a dispatcher",
    why: "The car is on private property, so a person sets up the tow.",
    next: "On a real line, a dispatcher would call Pat back at the number ending in 0147 to finish setting it up. This demo calls nobody.",
  });
  assert.equal(back.status, "Handed off");
  assert.equal(back.noPrice, null);
  const noNumber = jobCard({ job: 1, status: "callback", service: "Tow", pickup: "x", handoff: "Why." });
  assert.equal(noNumber.handoff.next, "On a real line, a dispatcher would take it from here. This demo calls nobody.");
  assert.equal(jobCard(BOOKED_TOW).handoff, null);
});

test("a job with no price and nobody to finish it says why, and promises no call", () => {
  const rv = jobCard({
    job: 1,
    status: "callback",
    service: "Tow",
    pickup: "Venice Beach",
    customer: "Pat",
    phone_last4: "0147",
    handoff: null,
    no_price: "BSV Towing doesn't work on an RV or motorhome.",
  });
  assert.equal(rv.status, "Not booked");
  assert.equal(rv.handoff, null);
  assert.deepEqual(rv.noPrice, { title: "Not booked", text: "BSV Towing doesn't work on an RV or motorhome." });
  const plain = jobCard({ job: 1, status: "callback", service: "Tow", pickup: "x" });
  assert.equal(plain.noPrice.text, "No price was given for this job, and the demo calls nobody back.");
  assert.equal(jobCard(BOOKED_TOW).noPrice, null);
});

test("a tow's stops show between the pickup and the drop-off", () => {
  const one = jobCard({ ...BOOKED_TOW, stops: ["Pico and Western"] });
  assert.deepEqual(one.lines.slice(0, 3).map((line) => line.label), ["Pickup", "Stop", "Drop-off"]);
  const two = jobCard({ ...BOOKED_TOW, stops: ["A", "", "B"] });
  assert.deepEqual(two.lines.slice(1, 3), [
    { label: "Stop 1", text: "A" },
    { label: "Stop 2", text: "B" },
  ]);
});

test("a change asked after the booking shows on a booked card only", () => {
  assert.equal(jobCard({ ...BOOKED_TOW, change_asked: true }).change.title, "Change asked");
  assert.equal(jobCard(BOOKED_TOW).change, null);
  assert.equal(jobCard({ ...BOOKED_TOW, status: "quote", change_asked: true }).change, null);
});

test("a new job is announced for screen readers", () => {
  assert.equal(
    jobAnnouncement({ job: 1, status: "booked", service: "Tow", pickup: "x", price_cents: 16000, you_pay_cents: 16000 }),
    "New job on your board: Tow, booked, you pay $160.",
  );
  assert.equal(
    jobAnnouncement({ job: 1, status: "callback", service: "Tow", pickup: "x", handoff: "Why." }),
    "New job on your board: Tow, handed off.",
  );
  assert.equal(
    jobAnnouncement({ job: 1, status: "callback", service: "Tow", pickup: "x" }),
    "New job on your board: Tow, not booked.",
  );
  assert.equal(
    jobAnnouncement({ job: 1, status: "booked", service: "Tow", pickup: "x", price_cents: 16000, you_pay_cents: 16000 }, true),
    "Your job changed: Tow, booked, you pay $160.",
  );
});

test("a call's time is shown in the visitor's own time zone", () => {
  assert.equal(callTime("2026-12-07T22:41:00Z", "America/Los_Angeles"), "2:41 PM");
  assert.equal(callTime("2026-12-07T22:41:00Z", "America/Mexico_City"), "4:41 PM");
  assert.equal(callTime("not a time"), "");
  // A code's end time comes as milliseconds on the page's clock.
  assert.equal(callTime(Date.parse("2026-12-07T22:52:00Z"), "America/Los_Angeles"), "2:52 PM");
});

test("a call's heading says whether it came from the phone or the browser", () => {
  const at = "2026-12-07T22:41:00Z";
  const la = "America/Los_Angeles";
  assert.equal(callHeading({ way: "phone", started_at: at }, la), "Phone call at 2:41 PM");
  assert.equal(callHeading({ way: "browser", started_at: at }, la), "Browser call at 2:41 PM");
  assert.equal(callHeading({ started_at: at }, la), "Browser call at 2:41 PM");
  assert.equal(callHeading({ way: "phone", started_at: "not a time" }), "Phone call");
});

test("the call clock counts minutes and seconds", () => {
  assert.equal(clock(0), "0:00");
  assert.equal(clock(65.9), "1:05");
  assert.equal(clock(300), "5:00");
  assert.equal(clock(-3), "0:00");
});

test("each problem gets plain words, and the server's own reason when it's written for visitors", () => {
  assert.match(problemText(0), /couldn't reach/);
  assert.match(problemText(403), /robot check/);
  assert.equal(problemText(409, "No calls left today"), "No calls left today.");
  assert.match(problemText(429), /Wait a minute/);
  assert.match(problemText(429, "Too many requests. Try again in a minute."), /Wait a minute/);
  assert.equal(problemText(429, TOO_MANY_CODES), TOO_MANY_CODES);
  assert.equal(
    problemText(503, "The demo line isn't answering. Try again in a minute."),
    "The demo line isn't answering. Try again in a minute.",
  );
  assert.equal(
    problemText(503, "The robot check isn't answering"),
    "The robot check isn't answering. Try again in a minute.",
  );
  assert.equal(problemText(503, "Try again in a moment"), "Something on our side didn't answer. Try again in a moment.");
  assert.equal(problemText(401), "Your visit ran out. Press Try again to open a new one.");
  assert.equal(problemText(503, "Calls are not set up"), "The demo is closed right now. Please try again later.");
  assert.equal(problemText(503, "<b>anything else</b>"), "The demo is closed right now. Please try again later.");
  assert.match(problemText(500), /Something went wrong/);
});

test("a microphone problem always says no call was used", () => {
  for (const name of ["NotAllowedError", "SecurityError", "NotFoundError", "NotReadableError", "Unsupported", "AbortError", undefined]) {
    assert.match(microphoneProblem(name), /No call was used\.$/, String(name));
  }
  assert.match(microphoneProblem("NotAllowedError"), /LinkedIn/);
});

test("the end of a call says who ended it", () => {
  assert.equal(endedText({ reason: "user" }), "You hung up.");
  assert.equal(endedText({ reason: "agent" }), "The dispatcher ended the call.");
  assert.equal(endedText({ reason: "error", message: "x" }), "The call dropped.");
  assert.equal(
    endedText({ reason: "error", message: "x", context: { type: "max_duration_exceeded" } }),
    "The call reached its 5-minute limit.",
  );
  assert.equal(endedText(undefined), "The call dropped.");
});

test("a call that never connected says it used a call, and suggests again only with one left", () => {
  assert.equal(
    failedCallText(true, { yours: 1, demo: 10 }),
    "The dispatcher didn't pick up. Both demo lines may be busy. This try used one of your calls. If it never started, you get it back in about 25 minutes. Try again in a few minutes.",
  );
  assert.equal(
    failedCallText(true, { yours: 0, demo: 10 }),
    "The dispatcher didn't pick up. Both demo lines may be busy. This try used one of your calls. If it never started, you get it back in about 25 minutes.",
  );
  assert.equal(
    failedCallText(false, { yours: 1, demo: 0 }),
    "The call couldn't connect. Some work networks and VPNs block browser calls. This try used one of your calls. If it never started, you get it back in about 25 minutes.",
  );
  assert.match(failedCallText(false, { yours: 1, demo: 3 }), /Try again on another network\.$/);
});

test("the board is asked every 2 seconds during and after a call, and not otherwise", () => {
  const now = 1_000_000;
  assert.equal(nextPoll({ now, fastUntil: now + 1, hidden: false, status: 200 }), FAST_POLL_MS);
  assert.equal(nextPoll({ now, fastUntil: now, hidden: false, status: 200 }), null);
  assert.equal(nextPoll({ now, fastUntil: now + AFTER_CALL_MS, hidden: true, status: 200 }), null);
  assert.equal(nextPoll({ now, fastUntil: now + AFTER_CALL_MS, hidden: false, status: 401 }), null);
});

test("after too many requests the board waits at least a minute", () => {
  const now = 0;
  const fastUntil = 10 * 60_000;
  assert.equal(nextPoll({ now, fastUntil, hidden: false, status: 429, retryAfterSeconds: 60 }), 60_000);
  assert.equal(nextPoll({ now, fastUntil, hidden: false, status: 429, retryAfterSeconds: 0 }), 60_000);
  assert.equal(nextPoll({ now, fastUntil, hidden: false, status: 429, retryAfterSeconds: 120 }), 120_000);
  assert.equal(nextPoll({ now: fastUntil, fastUntil, hidden: false, status: 429, retryAfterSeconds: 60 }), null);
});

test("when the server fails, the board waits longer each time, up to 30 seconds", () => {
  const waits = [1, 2, 3, 4, 5, 6, 10].map((failures) =>
    nextPoll({ now: 0, fastUntil: 1e9, hidden: false, status: 503, failures }),
  );
  assert.deepEqual(waits, [2000, 4000, 8000, 16000, 30000, 30000, 30000]);
  assert.ok(waits.every((wait) => wait <= LONGEST_BACKOFF_MS));
});

test("Retry-After is read as seconds, and odd values count as none", () => {
  assert.equal(retryAfter("60"), 60);
  assert.equal(retryAfter(null), 0);
  assert.equal(retryAfter("soon"), 0);
  assert.equal(retryAfter("-5"), 0);
  assert.equal(retryAfter("999999"), 600);
});

test("the calls left are only taken from an answer that really has them", () => {
  assert.deepEqual(callsLeftFrom({ your_calls_left: 1, demo_calls_left: 19 }), { yours: 1, demo: 19 });
  assert.equal(callsLeftFrom({ your_calls_left: "1", demo_calls_left: 19 }), null);
  assert.equal(callsLeftFrom({ your_calls_left: -1, demo_calls_left: 19 }), null);
  assert.equal(callsLeftFrom(null), null);
});

test("a call only starts with a whole pass from the server", () => {
  const answer = {
    conversation_token: "abc.def.ghi",
    conversation_id: "conv_123",
    dynamic_variables: { agent_name: "Daniel", caller_phone: "" },
    start_procedure_ids: ["agtprc_1", "agtprc_2"],
    your_calls_left: 1,
    demo_calls_left: 19,
  };
  assert.deepEqual(callPass(answer), {
    conversationToken: "abc.def.ghi",
    dynamicVariables: { agent_name: "Daniel", caller_phone: "" },
    startProcedureIds: ["agtprc_1", "agtprc_2"],
  });
  assert.equal(callPass({ ...answer, conversation_token: "" }), null);
  assert.equal(callPass({ ...answer, dynamic_variables: ["x"] }), null);
  assert.equal(callPass({ ...answer, dynamic_variables: { agent_name: 5 } }), null);
  assert.equal(callPass({ ...answer, start_procedure_ids: "agtprc_1" }), null);
  assert.equal(callPass(null), null);
});

test("a phone code is only shown when the server's answer is whole", () => {
  const good = { code: "0417", seconds_left: 600, phone_number: "(424) 367-1421" };
  assert.deepEqual(phoneCode(good, 1_000), {
    code: "0417",
    spoken: "0 4 1 7",
    number: "(424) 367-1421",
    tel: "tel:+14243671421",
    expiresAt: 601_000,
  });
  for (const bad of [
    null,
    {},
    { ...good, code: "417" },
    { ...good, code: "41700" },
    { ...good, code: 4170 },
    { ...good, code: "41a7" },
    { ...good, code: "4170\n" },
    { ...good, seconds_left: 0 },
    { ...good, seconds_left: -5 },
    { ...good, seconds_left: 1.5 },
    { ...good, seconds_left: "600" },
    { ...good, seconds_left: 99_999 },
    { ...good, phone_number: "" },
    { ...good, phone_number: "+14243671421" },
    { ...good, phone_number: "(424) 367-1421 or javascript:alert(1)" },
    { ...good, phone_number: "(024) 367-1421" },
  ]) {
    assert.equal(phoneCode(bad, 1_000), null, JSON.stringify(bad));
  }
});

test("a code counts as used once a new phone call with that very code shows up", () => {
  const browser = { conversation_id: "conv_b", way: "browser", code: null, jobs: [] };
  const oldPhone = { conversation_id: "conv_p1", way: "phone", code: "4817", jobs: [] };
  const otherCode = { conversation_id: "conv_p2", way: "phone", code: "1111", jobs: [] };
  const newPhone = { conversation_id: "conv_p3", way: "phone", code: "4817", jobs: [] };
  assert.deepEqual([...phoneCallIds([browser, oldPhone, newPhone])], ["conv_p1", "conv_p3"]);
  assert.deepEqual([...phoneCallIds(null)], []);

  const before = phoneCallIds([browser, oldPhone]);
  assert.equal(codeCall([browser, oldPhone], before, "4817"), null, "nothing new: the same digits from an earlier code");
  assert.equal(codeCall([{ ...browser, conversation_id: "conv_b2" }, oldPhone], before, "4817"), null, "a browser call isn't the code");
  assert.equal(codeCall([otherCode, browser, oldPhone], before, "4817"), null, "another code's phone call isn't this code's");
  assert.equal(codeCall([newPhone, otherCode, browser, oldPhone], before, "4817"), "conv_p3");
  assert.equal(codeCall([], before, "4817"), null);
  assert.equal(codeCall(undefined, before, "4817"), null);
});

test("calls that may still be on are the unscored ones that started in the last few minutes", () => {
  const now = Date.parse("2026-12-21T20:10:00Z");
  const call = (id, way, startedAt) => ({ conversation_id: id, way, started_at: startedAt, jobs: [] });
  const calls = [
    call("conv_new", "phone", "2026-12-21T20:08:00Z"),
    call("conv_ahead", "phone", "2026-12-21T20:10:30Z"),
    call("conv_browser", "browser", "2026-12-21T20:09:00Z"),
    { ...call("conv_scored", "phone", "2026-12-21T20:09:00Z"), review: { score: 10 } },
    call("conv_old", "phone", "2026-12-21T20:03:59Z"),
    call("conv_far_ahead", "phone", "2026-12-21T21:10:00Z"),
    call("conv_odd", "phone", "not a time"),
  ];
  // 6 minutes: a call lasts at most 5. A server clock a little ahead of the page's still counts,
  // but not an hour ahead (a page clock that slow would make every call of the hour look new).
  assert.deepEqual(recentCalls(calls, now, 6 * 60_000), [
    { id: "conv_new", startedAt: Date.parse("2026-12-21T20:08:00Z") },
    { id: "conv_ahead", startedAt: Date.parse("2026-12-21T20:10:30Z") },
    { id: "conv_browser", startedAt: Date.parse("2026-12-21T20:09:00Z") },
  ]);
  assert.deepEqual(recentCalls(null, now, 6 * 60_000), []);
});

test("a new board says which phone call used the code and which calls to watch", () => {
  const now = Date.parse("2026-12-21T20:10:00Z");
  const call = (id, code, startedAt) => ({ conversation_id: id, way: "phone", code, started_at: startedAt, jobs: [] });
  const shown = { code: "4817", before: new Set(["conv_earlier"]) };
  const earlier = call("conv_earlier", "4817", "2026-12-21T19:00:00Z");
  const fresh = call("conv_fresh", "4817", "2026-12-21T20:09:00Z");
  const left = { yours: 1, demo: 19 };

  const news = boardNews({ calls: [fresh, earlier], now, shown, watched: new Set(), left });
  assert.equal(news.usedBy, "conv_fresh");
  assert.deepEqual(news.watch, [{ id: "conv_fresh", startedAt: Date.parse("2026-12-21T20:09:00Z") }]);
  assert.equal(news.liveUntil, Date.parse("2026-12-21T20:09:00Z") + MAYBE_ON_MS);
  assert.equal(news.codeOut, false);

  // Already watched: nothing new to watch, and nothing counts as on because of it.
  const again = boardNews({ calls: [fresh, earlier], now, shown: null, watched: new Set(["conv_fresh"]), left });
  assert.deepEqual([again.usedBy, again.watch, again.liveUntil], [null, [], 0]);

  // The page was hidden for the whole call: the code's call is found after it ended. It's
  // watched from its own start (so not for long), and doesn't count as still on.
  const ended = call("conv_ended", "4817", "2026-12-21T20:02:00Z");
  const late = boardNews({ calls: [ended, earlier], now, shown, watched: new Set(), left });
  assert.equal(late.usedBy, "conv_ended");
  assert.deepEqual(late.watch, [{ id: "conv_ended", startedAt: Date.parse("2026-12-21T20:02:00Z") }]);
  assert.equal(late.liveUntil, 0);

  // While the page says the score is coming, it's asking for it: a page opened 7 minutes into
  // it all watches the call, but the call itself can't be on anymore.
  const justOver = call("conv_over", "1111", "2026-12-21T20:03:00Z");
  assert.equal(scoreWait(justOver, undefined, now).text, SCORE_COMING);
  const scoring = boardNews({ calls: [justOver], now, shown: null, watched: new Set(), left });
  assert.deepEqual([scoring.watch.map((item) => item.id), scoring.liveUntil], [["conv_over"], 0]);

  // The code's call already has its score: it's over, so there's nothing to watch.
  const scored = { ...fresh, review: { score: 10 } };
  const done = boardNews({ calls: [scored, earlier], now, shown, watched: new Set(), left });
  assert.deepEqual([done.usedBy, done.watch, done.liveUntil], ["conv_fresh", [], 0]);

  // No calls left: the shown code can't start a call, so the page stops watching for it.
  const out = boardNews({ calls: [earlier], now, shown, watched: new Set(), left: { yours: 0, demo: 19 } });
  assert.deepEqual([out.usedBy, out.codeOut], [null, true]);
  assert.equal(boardNews({ calls: [earlier], now, shown: null, watched: new Set(), left: { yours: 0, demo: 19 } }).codeOut, false);
});

test("after a failed code request, a working code stays, but a code whose call came in is used", () => {
  const code = { code: "4817", spoken: "4 8 1 7" };
  const shown = { phase: "shown", code, expired: false, note: "", said: "" };
  assert.deepEqual(codeAfterProblem(shown, false, "Try again."), { ...shown, note: "Try again." });
  assert.deepEqual(codeAfterProblem(shown, true, "Try again."), {
    ...shown,
    phase: "used",
    note: "Try again.",
    said: CODE_USED_SAID,
  });
  const none = { phase: "none", code: null, expired: false, note: "", said: "" };
  assert.deepEqual(codeAfterProblem(none, true, "No calls left today."), { ...none, note: "No calls left today." });
  const used = { ...shown, phase: "used", said: "old words" };
  assert.deepEqual(codeAfterProblem(used, true, "Try again."), { ...used, note: "Try again.", said: "" });
});

const REVIEW = {
  score: 6,
  no_score: null,
  reasons: [
    { points: 10, text: "Booked the job", quote: null },
    { points: -2, text: "Pushed back a lot on the price", quote: "that's <b>way</b> too much" },
    { points: -2, text: "Sounded upset", quote: "come on" },
    { points: 0, text: "No dispatcher mistakes found", quote: null },
  ],
  seconds: 106,
  cost_cents: 40,
};

test("a call's score reads like a receipt, with quotes kept as plain words", () => {
  const review = callReview({ review: REVIEW });
  assert.equal(review.score, 6);
  assert.equal(review.level, "fair");
  assert.deepEqual(review.lines, [
    { text: "Booked the job", quote: "", points: "10" },
    { text: "Pushed back a lot on the price", quote: "that's <b>way</b> too much", points: "−2" },
    { text: "Sounded upset", quote: "come on", points: "−2" },
    { text: "No dispatcher mistakes found", quote: "", points: "0" },
  ]);
  assert.deepEqual(review.facts, [
    { label: "Length", text: "1:46" },
    { label: "Cost to run", text: "About $0.40" },
  ]);
  assert.equal(review.note, "");
  assert.equal(callReview({}), null, "not scored yet");
  assert.equal(callReview({ review: null }), null);
});

test("a score that stops at 1 says why its points don't add up", () => {
  const reasons = [{ points: 4, text: "Ended before there was a price" }, { points: -5, text: "Many things" }];
  const review = callReview({ review: { ...REVIEW, score: 1, reasons } });
  assert.deepEqual([review.level, review.note], ["low", "A score never goes below 1."]);
  // Reasons that didn't read back: the score still shows, with nothing to explain.
  assert.equal(callReview({ review: { ...REVIEW, score: 9, reasons: [] } }).note, "");
  assert.deepEqual(callReview({ review: { ...REVIEW, reasons: [null, { text: "no points" }, { points: 1 }] } }).lines, []);
});

test("a very long quote is cut short", () => {
  const reasons = [{ points: -1, text: "Asked twice", quote: "word ".repeat(800) }];
  const [line] = callReview({ review: { ...REVIEW, reasons } }).lines;
  assert.ok(line.quote.length <= 201 && line.quote.endsWith("word…"));
});

test("a call with no score says why, and what's known about it", () => {
  const silent = { ...REVIEW, score: null, no_score: "Nobody said anything.", reasons: [], seconds: 0, cost_cents: 0 };
  assert.deepEqual(callReview({ review: silent }), {
    score: null,
    why: "Nobody said anything.",
    facts: [{ label: "Cost to run", text: "Under 1 cent" }],
  });
  assert.deepEqual(callReview({ review: { score: null, cost_cents: null } }), {
    score: null,
    why: "This call has no score.",
    facts: [],
  });
});

test("until its score comes, a call says what the page knows", () => {
  const start = Date.parse("2026-12-21T20:00:00Z");
  const call = { started_at: "2026-12-21T20:00:00Z" };
  // A phone call, or one from before a reload: the page never hears when it ends.
  assert.deepEqual(scoreWait(call, undefined, start + 60_000), { text: SCORE_COMING, until: start + LONGEST_WATCH_MS });
  // A browser call made on this page: the page knows when it ended.
  const end = { at: start + 90_000, connected: true };
  const scoring = scoreWait(call, end, end.at + 5_000);
  assert.match(scoring.text, /being scored/);
  assert.equal(scoring.until, end.at + AFTER_CALL_MS);
  // Late: each wait ends where the next words start.
  for (const [known, until] of [[undefined, start + LONGEST_WATCH_MS], [end, scoring.until]]) {
    const late = scoreWait(call, known, until);
    assert.match(late.text, /longer than usual/);
    assert.equal(late.until, start + LATE_SCORE_MS);
  }
  assert.deepEqual(scoreWait(call, end, start + LATE_SCORE_MS), { text: "This call has no score.", until: null });
  assert.match(scoreWait(call, { at: start, connected: false }, start).text, /didn't connect/);
  assert.equal(scoreWait({ started_at: "odd" }, undefined, start).until, null);
});

test("screen readers hear each new score, and which call it's for", () => {
  const call = { conversation_id: "conv_1", way: "phone", started_at: "2026-12-21T20:00:00Z", review: REVIEW };
  assert.equal(scoreAnnouncement(call, "America/Los_Angeles").replace(/\s/g, " "), "Phone call at 12:00 PM: it scored 6 out of 10.");
  const silent = { ...call, review: { score: null, no_score: "Nobody said anything." } };
  assert.match(scoreAnnouncement(silent, "UTC"), /: Nobody said anything\.$/);
  assert.deepEqual([...scoreKeys([call, { conversation_id: "conv_2" }, null])], ["conv_1#score"]);
  assert.deepEqual([...scoreKeys(undefined)], []);
});
