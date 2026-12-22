// The demo page's plain logic: suggested places, the calls-left lines, money, the job
// cards' words, a call's score, the phone code, the messages for each problem, and when to
// ask for the board again. Nothing here touches the page or the network, so tests/web/ checks it all
// with Node.

/** Calls each visitor gets a day, and the whole demo (the server's limits, in visitors.py). */
export const CALLS_PER_VISITOR = 2;
export const DEMO_CALLS_PER_DAY = 20;

/** How often the page asks for the board while a call is on (and just after it), and while a
 * phone code works. */
export const FAST_POLL_MS = 2000;
/** How long the page keeps asking every 2 seconds after a call ends. */
export const AFTER_CALL_MS = 120_000;
/** How long the page keeps asking after a phone code runs out, in case it was typed at the
 * last moment (the phone call shows up on the board a few seconds after the code is typed). */
export const AFTER_CODE_MS = 60_000;
/** The longest wait between tries when the server keeps failing. */
export const LONGEST_BACKOFF_MS = 30_000;

/** The longest a call lasts (the agent hangs up at 5 minutes). */
export const LONGEST_CALL_SECONDS = 300;
/** How long after its start a call may still be on: the longest call, plus a minute. */
export const MAYBE_ON_MS = (LONGEST_CALL_SECONDS + 60) * 1000;
/** How long after its start the page watches a call it never heard the end of. */
export const LONGEST_WATCH_MS = MAYBE_ON_MS + AFTER_CALL_MS;
/** How long after a call's start a score may still come. The server looks for calls that
 * still need one every 5 minutes and tries each at most 3 times. */
export const LATE_SCORE_MS = 30 * 60_000;

/**
 * Two different places from the same area, picked at random. `random` returns a number
 * from 0 up to (not including) 1, like Math.random. A pair different from `previous` is
 * picked whenever one exists, so pressing the button always changes something.
 */
export function pickPair(areas, random = Math.random, previous = null) {
  const pairs = [];
  for (const { area, places } of areas) {
    for (const pickup of places) {
      for (const dropoff of places) {
        if (pickup !== dropoff) pairs.push({ area, pickup, dropoff });
      }
    }
  }
  const fresh = pairs.filter(
    (pair) => !previous || pair.pickup !== previous.pickup || pair.dropoff !== previous.dropoff,
  );
  const choices = fresh.length ? fresh : pairs;
  return choices[Math.min(choices.length - 1, Math.floor(random() * choices.length))];
}

/** "1 call", "2 calls". */
function calls(count) {
  return `${count} ${count === 1 ? "call" : "calls"}`;
}

/** The two calls-left lines. Only what's left is shown, never what's used. */
export function callsLeftLines({ yours, demo }) {
  const mine =
    yours <= CALLS_PER_VISITOR
      ? `${yours} of your ${CALLS_PER_VISITOR} calls left today`
      : `${calls(yours)} left for you today`;
  return { yours: mine, demo: `${demo} demo ${demo === 1 ? "call" : "calls"} left today` };
}

/** Whether the Talk button can start a call. */
export function canCall(left) {
  return Boolean(left) && left.yours > 0 && left.demo > 0;
}

/** Why the visitor can't call right now, or "" when they can. */
export function noCallsReason(left) {
  if (!left || canCall(left)) return "";
  if (left.yours <= 0) {
    return "No calls left for you today. They come back at midnight Los Angeles time.";
  }
  return "The demo line is resting: all of the demo's calls are used for now. Please try again another day.";
}

/** Whole cents as dollars: 16000 is "$160", 16050 is "$160.50". */
export function money(cents) {
  const whole = Number.isInteger(cents / 100);
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: whole ? 0 : 2,
    maximumFractionDigits: 2,
  }).format(cents / 100);
}

const STATUS_WORDS = { booked: "Booked", quote: "Price given", callback: "Handed off" };
/** What a job with no price says when the server gives no reason (the server's NO_PRICE). */
const NO_PRICE = "No price was given for this job, and the demo calls nobody back.";

/** The last 4 digits of a phone number, or "" when the value isn't exactly 4 digits.
 * The server only ever saves the last 4. */
function lastFour(value) {
  return typeof value === "string" && /^\d{4}$/.test(value) ? value : "";
}

/** "Pat Example, phone ending in 0147": a name and the last 4 digits of a number, either
 * one alone, or "" when there's neither. */
function who(name, last4) {
  const ending = lastFour(last4);
  if (name && ending) return `${name}, phone ending in ${ending}`;
  if (ending) return `Phone ending in ${ending}`;
  return name || "";
}

/** A tow's driving distance, "12.4 miles", or "" when there is none (roadside help). */
function miles(value) {
  return Number.isFinite(value) && value > 0 ? `${value.toFixed(1)} miles` : "";
}

/** The rows of a list of facts, keeping only the ones with words in them. */
function factRows(facts) {
  return (Array.isArray(facts) ? facts : [])
    .filter((fact) => fact && typeof fact.label === "string" && typeof fact.text === "string" && fact.text)
    .map((fact) => ({ label: fact.label, text: fact.text }));
}

/**
 * The map in "Job details", or null when the server has none for this job. `url` is a picture
 * on our own server, `alt` is what a screen reader says instead of showing it, and `key`
 * says what the pins mean.
 */
function jobMap(job, stops) {
  const url = job.map?.url;
  if (typeof url !== "string" || !url.startsWith("/api/map?")) return null;
  if (job.map.has_route !== true) {
    return { url, title: "Where the car is", alt: `Map of the pickup: ${job.pickup}.`, key: "The car marks the pickup." };
  }
  const through = stops.length > 0 ? `, with ${stops.length} ${stops.length === 1 ? "stop" : "stops"} on the way` : "";
  const numbers = stops.length > 0 ? " Numbered pins are the stops." : "";
  return {
    url,
    title: "The route",
    alt: `Map of the route from ${job.pickup} to ${job.dropoff || "the drop-off"}${through}.`,
    key: `The car marks the pickup, the checkered flag the drop-off.${numbers}`,
  };
}

/**
 * The words on one job card. Everything in a job came from a caller or from Google, so
 * the page shows these as plain text, never as HTML.
 *
 * Always on the card: the facts and the price. A booked job adds the text message the
 * customer would get, and the change asked after the booking, if any. A job with no price
 * adds why a person finishes it (handed off), or why it has no price (not booked, with no
 * promise of a call). Behind "Job details": the map, how the price was worked out, line by
 * line, and what the dispatcher wrote down.
 */
export function jobCard(job) {
  const lines = [];
  lines.push({ label: "Pickup", text: job.pickup });
  const stops = (Array.isArray(job.stops) ? job.stops : []).filter((stop) => typeof stop === "string" && stop);
  stops.forEach((stop, index) => lines.push({ label: stops.length > 1 ? `Stop ${index + 1}` : "Stop", text: stop }));
  if (job.dropoff) lines.push({ label: "Drop-off", text: job.dropoff });
  const trip = miles(job.trip_miles);
  if (trip) lines.push({ label: "Trip", text: `${trip} by road` });
  if (job.vehicle) lines.push({ label: "Vehicle", text: job.vehicle });
  const customer = who(job.customer, job.phone_last4);
  if (customer) lines.push({ label: "Customer", text: customer });

  const prices = [];
  if (Number.isInteger(job.price_cents)) {
    prices.push({ label: job.insurance_pays ? "Billed to insurance" : "Price", text: money(job.price_cents) });
    if (!job.insurance_pays && job.discount_cents > 0) {
      prices.push({ label: "Discount", text: `−${money(job.discount_cents)}` });
    }
    if (Number.isInteger(job.you_pay_cents)) {
      prices.push({ label: "You pay", text: money(job.you_pay_cents), main: true });
    }
  }

  // How the price was worked out: each line, then the same totals as the card, like a receipt.
  const priceLines = (Array.isArray(job.price_lines) ? job.price_lines : [])
    .filter((line) => line && typeof line.label === "string" && Number.isInteger(line.cents))
    .map((line) => ({ label: line.label, text: money(line.cents) }));
  const breakdown =
    priceLines.length > 0 ? [...priceLines, ...prices.map((price, index) => ({ ...price, sum: index === 0 }))] : [];
  const billedMore = trip && Number.isInteger(job.billed_miles) && job.billed_miles !== job.trip_miles;
  const milesNote =
    breakdown.length > 0 && billedMore ? `Every started mile counts, so ${trip} are billed as ${job.billed_miles}.` : "";
  const noted = factRows(job.noted);
  const map = jobMap(job, stops);

  const message = job.status === "booked" ? job.text_message : null;
  let textMessage = null;
  if (message && typeof message.text === "string" && message.text) {
    const to = lastFour(message.to_last4);
    textMessage = { to: to ? `To the phone ending in ${to}` : "To the customer's phone", text: message.text };
  }

  // A job with no price: a person finishes it when the server names why, otherwise it's
  // simply not booked, and nobody is promised a call.
  const handedOff = job.status === "callback" && typeof job.handoff === "string" && job.handoff !== "";
  let handoff = null;
  if (handedOff) {
    const name = job.customer || "the customer";
    const ending = lastFour(job.phone_last4);
    const next = ending
      ? `On a real line, a dispatcher would call ${name} back at the number ending in ${ending} to finish setting it up.`
      : "On a real line, a dispatcher would take it from here.";
    handoff = { title: "Passed to a dispatcher", why: job.handoff, next: `${next} This demo calls nobody.` };
  }
  const noPrice =
    job.status === "callback" && !handedOff
      ? { title: "Not booked", text: typeof job.no_price === "string" && job.no_price ? job.no_price : NO_PRICE }
      : null;
  const change =
    job.status === "booked" && job.change_asked === true
      ? {
          title: "Change asked",
          text: "The caller asked to change this booking. On a real line, the office would call back about it. This demo calls nobody.",
        }
      : null;

  return {
    status: noPrice ? "Not booked" : (STATUS_WORDS[job.status] ?? job.status),
    booked: job.status === "booked",
    title: job.service,
    lines,
    prices,
    textMessage,
    handoff,
    noPrice,
    change,
    details: map || breakdown.length > 0 || noted.length > 0 ? { map, breakdown, milesNote, noted } : null,
  };
}

/** A short summary of a new or changed job, for screen readers. */
export function jobAnnouncement(job, changed = false) {
  const card = jobCard(job);
  const pay = card.prices.find((price) => price.main);
  const what = changed ? "Your job changed" : "New job on your board";
  return `${what}: ${card.title}, ${card.status.toLowerCase()}${pay ? `, you pay ${pay.text}` : ""}.`;
}

/** The longest quote a score shows. A visitor can type a very long line into their own call. */
const LONGEST_QUOTE = 200;

function shortQuote(quote) {
  if (typeof quote !== "string" || !quote) return "";
  return quote.length > LONGEST_QUOTE ? `${quote.slice(0, LONGEST_QUOTE).trimEnd()}…` : quote;
}

/** Points like on a receipt: 10 is "10", minus 2 is "−2" (a real minus sign). */
function pointsText(points) {
  return points < 0 ? `−${-points}` : String(points);
}

/**
 * A finished call's score as the page shows it, or null while the call has no review yet:
 * the score, each reason with its points (they add up to the score, like a receipt), and
 * how long the call was and what it cost. A call with no score says `why` instead. Quotes
 * are someone's own words, so the page shows them as plain text, never as HTML.
 */
export function callReview(call) {
  const review = call?.review;
  if (!review) return null;
  const facts = [];
  if (Number.isInteger(review.seconds) && review.seconds > 0) {
    facts.push({ label: "Length", text: clock(review.seconds) });
  }
  if (Number.isInteger(review.cost_cents)) {
    facts.push({ label: "Cost to run", text: review.cost_cents > 0 ? `About ${money(review.cost_cents)}` : "Under 1 cent" });
  }
  if (!Number.isInteger(review.score)) {
    return { score: null, why: review.no_score || NO_SCORE, facts };
  }
  const reasons = (Array.isArray(review.reasons) ? review.reasons : []).filter(
    (reason) => reason && Number.isInteger(reason.points) && typeof reason.text === "string",
  );
  const sum = reasons.reduce((total, reason) => total + reason.points, 0);
  return {
    score: review.score,
    level: review.score >= 8 ? "good" : review.score >= 5 ? "fair" : "low",
    lines: reasons.map((reason) => ({
      text: reason.text,
      quote: shortQuote(reason.quote),
      points: pointsText(reason.points),
    })),
    note: reasons.length > 0 && sum < review.score ? "A score never goes below 1." : "",
    facts,
  };
}

const NO_SCORE = "This call has no score.";
/** What a call says while it may still be on. */
export const SCORE_COMING = "The score shows up here about 30 seconds after you hang up.";

/**
 * What a call with no score yet says, and until when (milliseconds on the page's clock, or
 * null when it won't change by itself). `end` is what the page knows about how the call
 * ended: when (`at`) and whether it ever connected. It only knows that for a browser call
 * made on this page: nobody tells it when a phone call ends, or one from before a reload.
 */
export function scoreWait(call, end, now) {
  if (end && !end.connected) {
    return { text: "This call didn't connect, so there's nothing to score.", until: null };
  }
  if (end && now < end.at + AFTER_CALL_MS) {
    return { text: "Your call is being scored. This takes about 30 seconds.", until: end.at + AFTER_CALL_MS };
  }
  const startedAt = new Date(call?.started_at).getTime();
  if (!end && now < startedAt + LONGEST_WATCH_MS) {
    return { text: SCORE_COMING, until: startedAt + LONGEST_WATCH_MS };
  }
  if (now < startedAt + LATE_SCORE_MS) {
    return {
      text: "The score is taking longer than usual. Reload the page in a few minutes. A call that never connected gets no score.",
      until: startedAt + LATE_SCORE_MS,
    };
  }
  return { text: NO_SCORE, until: null };
}

/** A call's score's key on the board, so the page can tell which scores are new. */
export function scoreKey(call) {
  return `${call.conversation_id}#score`;
}

/** The keys of the scores on a board (a review that gives no score counts too). */
export function scoreKeys(calls) {
  return new Set((Array.isArray(calls) ? calls : []).filter((call) => call?.review).map(scoreKey));
}

/** What screen readers hear when a call's score arrives. */
export function scoreAnnouncement(call, timeZone = undefined) {
  const review = callReview(call);
  const what = review.score === null ? review.why : `it scored ${review.score} out of 10.`;
  return `${callHeading(call, timeZone)}: ${what}`;
}

/** A job's key on the board, so the page can tell which cards are new. */
export function jobKey(call, job) {
  return `${call.conversation_id}#${job.job}`;
}

/** A time like "2:41 PM", in the visitor's own time zone: when a call started (the server's
 * "2026-12-07T23:31:00Z") or when a code runs out (milliseconds on the page's clock). */
export function callTime(when, timeZone = undefined) {
  const date = new Date(when);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone });
}

/** A call's heading on the board, like "Phone call at 2:41 PM". */
export function callHeading(call, timeZone = undefined) {
  const what = call?.way === "phone" ? "Phone call" : "Browser call";
  const time = callTime(call?.started_at, timeZone);
  return time ? `${what} at ${time}` : what;
}

/**
 * The phone code from /api/code, or null when anything is missing or odd. `now` is the
 * page's clock, so the code runs out on the page when it runs out on the server.
 * The number comes as people read it, "(424) 367-1421"; `tel` is the link a phone dials.
 */
export function phoneCode(answer, now = Date.now()) {
  const code = answer?.code;
  const seconds = answer?.seconds_left;
  const number = answer?.phone_number;
  const ok =
    typeof code === "string" &&
    /^[0-9]{4}$/.test(code) &&
    Number.isInteger(seconds) &&
    seconds > 0 &&
    seconds <= 3600 &&
    typeof number === "string" &&
    /^\([2-9][0-9]{2}\) [0-9]{3}-[0-9]{4}$/.test(number);
  if (!ok) return null;
  return {
    code,
    spoken: code.split("").join(" "),
    number,
    tel: `tel:+1${number.replace(/[^0-9]/g, "")}`,
    expiresAt: now + seconds * 1000,
  };
}

/** The ids of the phone calls on a board. */
export function phoneCallIds(calls) {
  return new Set(
    (Array.isArray(calls) ? calls : [])
      .filter((call) => call?.way === "phone" && typeof call.conversation_id === "string")
      .map((call) => call.conversation_id),
  );
}

/**
 * The id of the phone call that used the phone code `code`, or null while it isn't on the
 * board: a phone call this code started (the board says which code started each phone
 * call) that wasn't on the board when the code was handed out (`before`), since the same
 * digits can come back for a later code.
 */
export function codeCall(calls, before, code) {
  const call = (Array.isArray(calls) ? calls : []).find(
    (item) =>
      item?.way === "phone" &&
      item.code === code &&
      typeof item.conversation_id === "string" &&
      !before.has(item.conversation_id),
  );
  return call ? call.conversation_id : null;
}

/**
 * The calls on a board that started less than `withinMs` before `now` (milliseconds on the
 * page's clock) and have no review yet (a call is only reviewed once it's over): the ones
 * that may still be on or about to get their score, each as its id and its start. A page
 * opened in the middle of a phone call, or reloaded right after a browser call, keeps
 * watching the board for it this way. A start
 * as far in the future counts too, so a page clock that's a few minutes slow still works,
 * but a very slow clock doesn't make every call of the day look new.
 */
export function recentCalls(calls, now, withinMs) {
  const found = [];
  for (const call of Array.isArray(calls) ? calls : []) {
    if (typeof call?.conversation_id !== "string" || call.review) continue;
    const startedAt = new Date(call.started_at).getTime();
    if (!Number.isNaN(startedAt) && Math.abs(now - startedAt) < withinMs) {
      found.push({ id: call.conversation_id, startedAt });
    }
  }
  return found;
}

/**
 * What a new board means for the page, as plain facts to act on:
 * - `usedBy`: the id of the phone call that used the shown code (`shown` is its digits and
 *   the calls on the board when it was handed out), or null.
 * - `watch`: the calls to start watching, each with its start: the ones that may still be
 *   on, or get their score, and aren't `watched` yet, and the call that used the code (it's watched
 *   from its own start, so a call that ended while the page was hidden isn't watched long).
 *   A call that already has its review is over, so it's never watched.
 * - `liveUntil`: until when one of those calls may still be on (0 when none may be).
 * - `codeOut`: the shown code can't start a call anymore (no calls left), so the page stops
 *   watching for it.
 */
export function boardNews({ calls, now, shown, watched, left }) {
  const list = Array.isArray(calls) ? calls : [];
  const usedBy = shown ? codeCall(list, shown.before, shown.code) : null;
  // As long as scoreWait says the score is coming, the page has to be asking for it.
  const watch = recentCalls(list, now, LONGEST_WATCH_MS).filter((item) => !watched.has(item.id));
  const used = usedBy ? list.find((call) => call.conversation_id === usedBy) : null;
  if (used && !used.review && !watched.has(usedBy) && !watch.some((item) => item.id === usedBy)) {
    const startedAt = new Date(used.started_at).getTime();
    watch.push({ id: usedBy, startedAt: Number.isNaN(startedAt) ? now : startedAt });
  }
  const ends = watch.map((item) => Math.min(now, item.startedAt) + MAYBE_ON_MS);
  const liveUntil = Math.max(0, ...ends.filter((end) => end > now));
  const codeOut = Boolean(shown) && !usedBy && Boolean(left) && !canCall(left);
  return { usedBy, watch, liveUntil, codeOut };
}

/** What screen readers hear when the page sees the phone call that used its code. */
export const CODE_USED_SAID = "We got your phone call. Your job card shows up below.";

/**
 * What the code box shows after asking for a code went wrong: what was there before, with
 * the problem (a code that still works stays). But if a code was shown and its phone call
 * came in while the page was asking (`callCameIn`), it comes back as used, never as working.
 */
export function codeAfterProblem(before, callCameIn, note) {
  if (before.phase === "shown" && callCameIn) {
    return { ...before, phase: "used", note, said: CODE_USED_SAID };
  }
  return { ...before, note, said: "" };
}

/** Seconds as a clock: 65 is "1:05". */
export function clock(seconds) {
  const whole = Math.max(0, Math.floor(seconds));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

/** The server's words when one internet address holds too many working codes. */
export const TOO_MANY_CODES = "Too many phone codes from your internet address. Try again in 10 minutes.";

const SERVER_WORDS = new Set([
  "No calls left today",
  "The demo line isn't answering. Try again in a minute.",
  "The robot check isn't answering",
]);

/**
 * What to tell the visitor when the server says no. `status` is the HTTP status (0 when
 * the server couldn't be reached) and `detail` the server's own short reason.
 */
export function problemText(status, detail = "") {
  if (status === 0) return "We couldn't reach the demo. Check your connection, then try again.";
  if (status === 401) return "Your visit ran out. Press Try again to open a new one.";
  if (status === 403) return "The robot check didn't pass. Try again.";
  if (status === 409) return "No calls left today.";
  if (status === 422) return "The robot check sent something odd. Try again.";
  if (status === 429 && detail === TOO_MANY_CODES) return TOO_MANY_CODES;
  if (status === 429) return "Too many tries from your internet address. Wait a minute, then try again.";
  if (status === 503 && detail === "Try again in a moment") {
    return "Something on our side didn't answer. Try again in a moment.";
  }
  if (status === 503 && SERVER_WORDS.has(detail)) {
    return detail.endsWith(".") ? detail : `${detail}. Try again in a minute.`;
  }
  if (status === 503) return "The demo is closed right now. Please try again later.";
  return "Something went wrong. Try again in a minute.";
}

/** What to tell the visitor when the browser won't give the page the microphone. */
export function microphoneProblem(errorName) {
  if (errorName === "NotAllowedError" || errorName === "SecurityError") {
    return (
      "The call needs your microphone. Allow it in your browser's address bar, then press Talk again. " +
      "If you opened this link inside an app like LinkedIn, open it in Safari or Chrome instead. No call was used."
    );
  }
  if (errorName === "NotFoundError" || errorName === "OverconstrainedError") {
    return "We couldn't find a microphone. Plug one in or try a phone, then press Talk again. No call was used.";
  }
  if (errorName === "NotReadableError") {
    return "Another app is using your microphone. Close it, then press Talk again. No call was used.";
  }
  if (errorName === "Unsupported") {
    return "This browser can't make calls. Try Chrome, Safari, Edge or Firefox. No call was used.";
  }
  return "The microphone didn't start. Press Talk to try again. No call was used.";
}

/** What to tell the visitor when a call ends. `details` is what ElevenLabs' client says. */
export function endedText(details) {
  if (details?.reason === "user") return "You hung up.";
  if (details?.reason === "agent") return "The dispatcher ended the call.";
  if (details?.context?.type === "max_duration_exceeded") return "The call reached its 5-minute limit.";
  return "The call dropped.";
}

/**
 * What to tell the visitor when the call got its pass (so it counted) but never connected.
 * `busy` is true when no dispatcher joined within 30 seconds (both demo lines in use).
 * Trying again is only suggested when the visitor still has a call left.
 */
export function failedCallText(busy, left) {
  const what = busy
    ? "The dispatcher didn't pick up. Both demo lines may be busy."
    : "The call couldn't connect. Some work networks and VPNs block browser calls.";
  const again = canCall(left)
    ? busy
      ? " Try again in a few minutes."
      : " Try again on another network."
    : "";
  return `${what} This try used one of your calls. If it never started, you get it back in about 25 minutes.${again}`;
}

/**
 * How long to wait before asking for the board again, in milliseconds, or null to stop
 * asking until something happens (a call starts, or the visitor comes back to the tab).
 *
 * - Until `fastUntil` (while a call may be on, for 2 minutes after a browser call, and while
 *   a phone code works), every 2 seconds.
 * - Otherwise, not at all: the board only changes during a call.
 * - After "too many requests" (429), at least as long as the server asked (60 seconds).
 * - After other failures, 2, 4, 8, 16, then 30 seconds.
 * - Never while the tab is hidden, and never after "open the demo page again" (401).
 */
export function nextPoll({ now, fastUntil, hidden, status, failures = 0, retryAfterSeconds = 0 }) {
  if (hidden || status === 401 || now >= fastUntil) return null;
  if (status === 429) return Math.max(retryAfterSeconds, 60) * 1000;
  if (failures > 0) return Math.min(LONGEST_BACKOFF_MS, FAST_POLL_MS * 2 ** (failures - 1));
  return FAST_POLL_MS;
}

/** The calls left from a server answer, or null when the answer doesn't have them. */
export function callsLeftFrom(answer) {
  const yours = answer?.your_calls_left;
  const demo = answer?.demo_calls_left;
  if (!Number.isInteger(yours) || !Number.isInteger(demo) || yours < 0 || demo < 0) return null;
  return { yours, demo };
}

/** The pass from /api/token, or null when anything the call needs is missing. */
export function callPass(answer) {
  const values = answer?.dynamic_variables;
  const procedures = answer?.start_procedure_ids;
  const ok =
    typeof answer?.conversation_token === "string" &&
    answer.conversation_token.length > 0 &&
    values !== null &&
    typeof values === "object" &&
    !Array.isArray(values) &&
    Object.values(values).every((value) => typeof value === "string") &&
    Array.isArray(procedures) &&
    procedures.every((id) => typeof id === "string");
  if (!ok) return null;
  return {
    conversationToken: answer.conversation_token,
    dynamicVariables: values,
    startProcedureIds: procedures,
  };
}

/** The Retry-After header's seconds, or 0 when it's missing or not a plain number. */
export function retryAfter(header) {
  const seconds = Number(header);
  return Number.isFinite(seconds) && seconds > 0 ? Math.min(seconds, 600) : 0;
}
