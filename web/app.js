// The demo page: the "How to try it" card, the Talk button and the live board.
//
// How a visit goes:
// 1. The page asks the server for the visitor's board. A visitor with a working ticket
//    (a cookie the server set) gets it right away. Anyone else passes Cloudflare's robot
//    check (Turnstile, made for "visit") and gets a ticket from /api/session.
// 2. "Talk to the dispatcher" asks for the microphone first, so a visitor who says no
//    never uses up a call. Then a fresh robot check (made for "call"), then /api/token,
//    which counts the call and hands back ElevenLabs' pass for this one call.
// 3. ElevenLabs' own browser library starts the call with that pass, the values the call
//    starts with and the agent's two booking procedures, all decided by the server.
// 4. While the call is on, and for 2 minutes after, the page asks for the board every
//    2 seconds (watcher.js), so the job card pops up a few seconds after the agent saves it.
//    The call's score shows up the same way, about 30 seconds after it ends.
// 5. "Call from your phone instead" runs the same "call" robot check, then /api/code hands
//    back a 4-digit code and the demo's number. The page keeps asking for the board while
//    the code works. A new phone call on the board means the code was used: the page says
//    so and keeps asking while that call can still be on.
//
// The page never holds a key: the robot check's site key is public, and the call's pass
// only works for one call. Everything on a job card came from a caller or from Google, and
// a score can quote someone's words, so it's only ever shown as plain text (Preact does that for every value below).

import { html, render, useEffect, useRef, useState } from "./vendor/preact-htm.js";
import { AREAS } from "./places.js";
import { RobotCheck } from "./robot.js";
import { BoardWatcher } from "./watcher.js";
import {
  CALLS_PER_VISITOR,
  DEMO_CALLS_PER_DAY,
  LONGEST_CALL_SECONDS,
  callHeading,
  callPass,
  callReview,
  callTime,
  callsLeftFrom,
  CODE_USED_SAID,
  codeAfterProblem,
  boardNews,
  callsLeftLines,
  canCall,
  clock,
  endedText,
  failedCallText,
  jobAnnouncement,
  jobCard,
  jobKey,
  microphoneProblem,
  noCallsReason,
  phoneCallIds,
  phoneCode,
  pickPair,
  problemText,
  retryAfter,
  SCORE_COMING,
  scoreAnnouncement,
  scoreKey,
  scoreKeys,
  scoreWait,
} from "./logic.js";

/** Cloudflare Turnstile's site key for demo.brunostuger.com. It's public on purpose:
 * it only lets this page show the robot check. The secret half stays on the server. */
const TURNSTILE_SITE_KEY = "0x4AAAAAAGezaJF2Qg0gmHVY";
const TURNSTILE_SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
const ELEVENLABS_SCRIPT = "/vendor/elevenlabs-client.js";
const AUDIO_HELPER = "/vendor/rawAudioProcessor.js";
const RECORDED_CALL = "https://brunostuger.com/#work-1";

/** The longest the page waits for the server, and for the robot check. A pass gets longer than
 * the server's slowest answer (the robot check, ElevenLabs and the database together), so the
 * page never gives up on a call the server has already counted. */
const SERVER_MS = 20_000;
const PASS_MS = 30_000;
const ROBOT_CHECK_MS = 90_000;
/** After this long without the dispatcher picking up, the page says the line is busy. */
const BUSY_HINT_MS = 8_000;
/** Talk stays shut this long after a call ends, so a second tap on Hang up (the same spot)
 * can't start a new call. */
const AFTER_HANG_UP_MS = 1_500;

const ROBOT_PROBLEM =
  "The robot check didn't finish. If an ad blocker is on, allow challenges.cloudflare.com, then try again.";
const NOT_LOADED = "The call didn't load. Reload the page and try again. No call was used.";
const VISIT_RENEWED = "Your visit ran out, so the page opened a new one. Press Talk again.";
const CODE_GONE =
  "Your visit ran out, so the page opened a new one. Press Call from your phone instead for a new code.";
const SAME_CODE = "This code still works, so you got the same one.";
const NO_CODE = { phase: "none", code: null, expired: false, note: "", said: "" };
const NO_COOKIE =
  "Your browser didn't keep the demo's cookie, so it can't count your calls. Allow cookies for demo.brunostuger.com, then reload.";

// ---------------------------------------------------------------- the demo's server

/** Asks the demo's server. Never throws: a failed request comes back with status 0. */
async function ask(method, path, body = undefined, timeoutMs = SERVER_MS) {
  try {
    const response = await fetch(path, {
      method,
      headers: body ? { "content-type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
      credentials: "same-origin",
      cache: "no-store",
      signal: AbortSignal.timeout?.(timeoutMs),
    });
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    return {
      ok: response.ok && data !== null,
      status: response.status,
      data: response.ok ? data : null,
      detail: !response.ok && typeof data?.detail === "string" ? data.detail : "",
      retryAfter: retryAfter(response.headers.get("retry-after")),
    };
  } catch {
    return { ok: false, status: 0, data: null, detail: "", retryAfter: 0 };
  }
}

// ---------------------------------------------------------------- outside scripts

const scripts = new Map();

/** Loads a script once. A script that fails can be tried again later. */
function loadScript(src) {
  if (!scripts.has(src)) {
    const loading = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = src;
      script.async = true;
      script.onload = () => resolve();
      script.onerror = () => {
        scripts.delete(src);
        script.remove();
        reject(new Error(`${src} didn't load`));
      };
      document.head.append(script);
    });
    scripts.set(src, loading);
  }
  return scripts.get(src);
}

const robotOptions = {
  siteKey: TURNSTILE_SITE_KEY,
  load: () => loadScript(TURNSTILE_SCRIPT),
  turnstile: () => window.turnstile,
  timeoutMs: ROBOT_CHECK_MS,
};
const visitCheck = new RobotCheck("visit", robotOptions);
const callCheck = new RobotCheck("call", robotOptions);

// ---------------------------------------------------------------- the page

/** An empty box that Turnstile fills when it wants a click. Preact never touches what's in it. */
function RobotBox({ boxRef }) {
  return html`<div class="robot-box" ref=${boxRef}></div>`;
}

function HowTo({ pair, onSuggest }) {
  return html`
    <section class="card how" aria-labelledby="how-title">
      <h2 id="how-title">How to try it</h2>
      <ol class="steps">
        <li>
          Pick two places in Los Angeles County: where your car broke down and where it should
          go. A street address, a corner like Sunset and Vine, or a business name all work.
        </li>
        <li>
          Press <strong>Talk to the dispatcher</strong>, or call from your phone, and say what
          happened, with both places and your car.
        </li>
        <li>Hear the price and say yes. Your job card shows up below a few seconds later.</li>
        <li>Hang up. About 30 seconds later you see how the call scored, from 1 to 10, and why.</li>
      </ol>
      <div class="pair">
        <dl>
          <div><dt>Broke down at</dt><dd>${pair.pickup}</dd></div>
          <div><dt>Tow it to</dt><dd>${pair.dropoff}</dd></div>
        </dl>
        <button type="button" class="button ghost" onClick=${onSuggest}>Suggest two places</button>
      </div>
      <p class="say">
        You could say: "My car won't start at ${pair.pickup}, and I need it towed to ${pair.dropoff}."
      </p>
    </section>
  `;
}

const WAITING_WORDS = {
  microphone: "Allow the microphone to start the call.",
  robot: "Checking that you're a person…",
  pass: "Getting your call ready…",
  connecting: "Calling the dispatcher…",
  ending: "Hanging up…",
};

function CallPanel(props) {
  const { visit, left, call, mode, seconds, busyHint, onTalk, onHangUp, onRetryVisit } = props;
  const { callBox, talkButton, hangUpButton, noCallsText, codeBusy } = props;
  const lines = left ? callsLeftLines(left) : null;
  const reason = noCallsReason(left);
  const waiting = WAITING_WORDS[call.phase];
  const live = call.phase === "live";
  const idle = call.phase === "idle";

  let action;
  if (live || call.phase === "ending") {
    action = html`
      <button type="button" class="button hang-up" ref=${hangUpButton} onClick=${onHangUp} disabled=${!live}>
        Hang up
      </button>
    `;
  } else if (visit.state === "opening") {
    action = html`<p class="status">Opening your visit…</p>`;
  } else if (visit.state === "failed") {
    action = html`
      <p class="problem" role="alert">${visit.problem}</p>
      <button type="button" class="button" onClick=${onRetryVisit}>Try again</button>
    `;
  } else if (idle && reason) {
    action = html`
      <p class="no-calls" tabindex="-1" ref=${noCallsText}>${reason}</p>
      <p><a href=${RECORDED_CALL}>Hear a recorded call on brunostuger.com</a></p>
    `;
  } else {
    action = html`
      <button type="button" class="button talk" ref=${talkButton} onClick=${onTalk} disabled=${!idle || codeBusy}>
        <span class="mic" aria-hidden="true"></span>Talk to the dispatcher
      </button>
    `;
  }

  return html`
    <section class="card call" aria-labelledby="call-title">
      <h2 id="call-title">Call the dispatcher</h2>
      ${lines &&
      html`<p class="left"><strong>${lines.yours}</strong><span> · </span>${lines.demo}</p>`}
      <p class="why">
        Each call costs real money, so the demo has limits, mainly ${CALLS_PER_VISITOR} calls per
        visitor and ${DEMO_CALLS_PER_DAY} in total each day. The daily limits reset at midnight LA time.
      </p>
      <div class="action">${action}</div>
      ${props.phone}
      <div class="live">
        <div class="said" aria-live="polite">
          ${waiting && html`<p class="status">${waiting}</p>`}
          ${call.phase === "connecting" &&
          busyHint &&
          html`<p class="status">Waiting for a free line. This can take up to 30 seconds.</p>`}
          ${live && html`<p class="sr-only">You're connected. Go ahead and talk.</p>`}
          ${call.note && html`<p class="note">${call.note}</p>`}
        </div>
        ${live &&
        html`<p class="status">
          <span class=${`dot ${mode}`} aria-hidden="true"></span>
          ${mode === "speaking" ? "The dispatcher is talking" : "Listening. Go ahead."}
          <span class="timer"> · ${clock(seconds)} of ${clock(LONGEST_CALL_SECONDS)}</span>
        </p>`}
      </div>
      <${RobotBox} boxRef=${callBox} />
      <p class="small">
        Talk asks to use your microphone. Calls are recorded and an AI grades them, so use a
        made-up name, and when the dispatcher asks for your number, a made-up one with its area
        code, like (310) 555-0147. A call ends after 5 minutes. Job details are deleted after
        about 2 days, and recordings after about 30.
      </p>
    </section>
  `;
}

const CODE_WAITING = { robot: "Checking that you're a person…", asking: "Getting your code…" };

/** Calling the demo number instead: the button, then the code, then what happened to it. */
function PhonePanel(props) {
  const { code, left, call, visit, onGetCode, codeBox, phoneButton } = props;
  if (visit.state !== "ready") return null;
  const idle = call.phase === "idle";
  const can = canCall(left);
  const waiting = CODE_WAITING[code.phase];
  const shown = code.code;
  // A shown code stays on the page while a new one is being asked for.
  const working = code.phase === "shown" || (waiting && code.wasShown);

  let content = null;
  if (code.phase === "used" && shown) {
    content = html`
      <div class="code-box" tabindex="-1" ref=${codeBox}>
        <p class="code-title">Call from your phone</p>
        <p>
          We got your call with code ${shown.spoken}. Your job card shows up below a few seconds
          after the dispatcher saves it.
        </p>
        ${can &&
        html`<button type="button" class="button ghost" ref=${phoneButton} onClick=${onGetCode} disabled=${!idle}>
          Get a code for another call
        </button>`}
      </div>
    `;
  } else if (working && shown && can) {
    content = code.expired
      ? html`
          <div class="code-box" tabindex="-1" ref=${codeBox}>
            <p class="code-title">Call from your phone</p>
            <p>Your code ran out at ${callTime(shown.expiresAt)}.</p>
            <button type="button" class="button ghost" ref=${phoneButton} onClick=${onGetCode} disabled=${!idle}>
              Get a new code
            </button>
          </div>
        `
      : html`
          <div class="code-box" tabindex="-1" ref=${codeBox}>
            <p class="code-title">Call from your phone</p>
            <p>Call <a class="number" href=${shown.tel}>${shown.number}</a> and type this code when asked:</p>
            <p class="code">${shown.spoken}</p>
            <p class="code-small">
              It works once, until ${callTime(shown.expiresAt)}. Don't hide your caller ID: the
              demo counts calls by phone number too.
            </p>
            <button type="button" class="button ghost small-button" ref=${phoneButton} onClick=${onGetCode} disabled=${!idle || waiting}>
              Get a new code
            </button>
          </div>
        `;
  } else if (!waiting && idle && can) {
    content = html`
      <button type="button" class="button ghost wide" ref=${phoneButton} onClick=${onGetCode}>
        Call from your phone instead
      </button>
    `;
  }

  return html`
    <div class="phone">
      ${content}
      <div class="said" aria-live="polite">
        ${waiting && html`<p class="status">${waiting}</p>`}
        ${code.note && html`<p class="note">${code.note}</p>`}
        ${code.said && html`<p class="sr-only">${code.said}</p>`}
      </div>
    </div>
  `;
}

function Facts({ rows }) {
  return html`<dl class="facts">
    ${rows.map((row) => html`<div><dt>${row.label}</dt><dd>${row.text}</dd></div>`)}
  </dl>`;
}

/** The text a booked customer would get, drawn like a message on a phone. */
function TextMessage({ message }) {
  return html`
    <figure class="sms-preview">
      <figcaption>Text message · ${message.to}</figcaption>
      <p class="sms-bubble">${message.text}</p>
      <p class="sms-note">Shown here instead of sent: the demo sends no real texts.</p>
    </figure>
  `;
}

/**
 * Google's map of the job, as a picture from our own server. When it doesn't load, it says so,
 * and closing and opening "Job details" asks for it again.
 */
function JobMap({ map, open }) {
  const [failed, setFailed] = useState(false);
  // The picture's address, set only while "Job details" is open: each new map counts in the
  // day's budget, so a map nobody is looking at is never asked for.
  const [asked, setAsked] = useState("");
  useEffect(() => {
    if (!open) return;
    setAsked(map.url);
    setFailed(false); // a map that failed gets a new try now that somebody is looking
  }, [open, map.url]);
  return html`
    <section class="map">
      <h5>${map.title}</h5>
      ${failed
        ? html`<p class="map-problem">The map isn't loading right now.</p>`
        : asked &&
          html`<img src=${asked} alt=${map.alt} width="480" height="300" onError=${() => setFailed(true)} />
            <p class="map-key">${map.key}</p>`}
    </section>
  `;
}

function JobDetails({ id, details, open }) {
  return html`
    <div id=${id} class="details" hidden=${!open}>
      ${details.map && html`<${JobMap} map=${details.map} open=${open} />`}
      ${details.breakdown.length > 0 &&
      html`<section>
        <h5>How the price was worked out</h5>
        <dl class="breakdown">
          ${details.breakdown.map(
            (row) =>
              html`<div class=${`${row.sum ? "sum" : ""}${row.main ? " main" : ""}`}><dt>${row.label}</dt><dd>${row.text}</dd></div>`,
          )}
        </dl>
        ${details.milesNote && html`<p class="miles-note">${details.milesNote}</p>`}
      </section>`}
      ${details.noted.length > 0 &&
      html`<section>
        <h5>What the dispatcher wrote down</h5>
        <${Facts} rows=${details.noted} />
      </section>`}
    </div>
  `;
}

function JobCard({ call, job, fresh }) {
  const card = jobCard(job);
  const [open, setOpen] = useState(false);
  // An id the toggle button can point at: the call's id and the job's number, with anything
  // but letters, digits, "-" and "_" made a "-".
  const detailsId = `details-${jobKey(call, job).replace(/[^A-Za-z0-9_-]/g, "-")}`;
  return html`
    <article class=${`job${card.booked ? " booked" : ""}${fresh ? " pop" : ""}`}>
      <header>
        <h4>${card.title}</h4>
        <span class="badge">${card.status}</span>
      </header>
      <${Facts} rows=${card.lines} />
      ${card.prices.length > 0 &&
      html`<dl class="prices">
        ${card.prices.map(
          (price) =>
            html`<div class=${price.main ? "main" : ""}><dt>${price.label}</dt><dd>${price.text}</dd></div>`,
        )}
      </dl>`}
      ${card.textMessage && html`<${TextMessage} message=${card.textMessage} />`}
      ${card.handoff &&
      html`<div class="handoff">
        <h5>${card.handoff.title}</h5>
        ${card.handoff.why && html`<p>${card.handoff.why}</p>`}
        <p>${card.handoff.next}</p>
      </div>`}
      ${card.noPrice &&
      html`<div class="no-price">
        <h5>${card.noPrice.title}</h5>
        <p>${card.noPrice.text}</p>
      </div>`}
      ${card.change &&
      html`<div class="handoff">
        <h5>${card.change.title}</h5>
        <p>${card.change.text}</p>
      </div>`}
      ${card.details &&
      html`<button
          type="button"
          class="details-toggle"
          aria-expanded=${open ? "true" : "false"}
          aria-controls=${detailsId}
          onClick=${() => setOpen(!open)}
        >
          ${open ? "Hide job details" : "Job details"}<span class="chevron" aria-hidden="true"></span>
        </button>
        <${JobDetails} id=${detailsId} details=${card.details} open=${open} />`}
    </article>
  `;
}

/** A finished call's score with its reasons, like a receipt, or why it has no score. */
function ScoreCard({ review, fresh }) {
  const facts =
    review.facts.length > 0 &&
    html`<dl class="prices">
      ${review.facts.map((fact) => html`<div><dt>${fact.label}</dt><dd>${fact.text}</dd></div>`)}
    </dl>`;
  if (review.score === null) {
    return html`
      <section class=${`score${fresh ? " pop" : ""}`}>
        <h4>No score</h4>
        <p class="score-why">${review.why}</p>
        ${facts}
      </section>
    `;
  }
  return html`
    <section class=${`score ${review.level}${fresh ? " pop" : ""}`}>
      <header>
        <h4>Call score</h4>
        <p class="score-number">${review.score}<span> out of 10</span></p>
      </header>
      <dl class="breakdown">
        ${review.lines.map(
          (line) => html`<div>
            <dt>${line.text}${line.quote && html`<span class="quote">“${line.quote}”</span>`}</dt>
            <dd>${line.points}</dd>
          </div>`,
        )}
        <div class="sum main"><dt>Score</dt><dd>${review.score}</dd></div>
      </dl>
      ${review.note && html`<p class="score-small">${review.note}</p>`}
      ${facts}
      <p class="score-small">
        Python code looks for the dispatcher's mistakes, and an AI judge reads the caller's side.
      </p>
    </section>
  `;
}

/** What a call says until its score arrives. The words change by themselves when it's late. */
function ScoreWait({ call, end, live }) {
  const [, redraw] = useState(0);
  const { text, until } = live ? { text: SCORE_COMING, until: null } : scoreWait(call, end, Date.now());
  useEffect(() => {
    if (until === null) return undefined;
    // A moment later than needed, because a timer can go off a little early.
    const timer = setTimeout(() => redraw((count) => count + 1), Math.max(0, until - Date.now()) + 50);
    return () => clearTimeout(timer);
  }, [until]);
  return html`<p class="score-wait">${text}</p>`;
}

function Board({ calls, fresh, live, ends }) {
  return html`
    <section class="card board" aria-labelledby="board-title">
      <h2 id="board-title">Your calls</h2>
      ${calls.length === 0 &&
      html`<p class="empty">
        ${live
          ? "Your job card shows up here a few seconds after the dispatcher saves your job."
          : "No calls yet. Your job card shows up here a few seconds after you book, and the call's score about 30 seconds after you hang up."}
      </p>`}
      ${calls.map((call, index) => {
        const review = callReview(call);
        const end = ends[call.conversation_id];
        // Only the newest call can still be on, and not once its end or its score is here.
        const stillOn = live && index === 0 && !review && !end;
        return html`
          <div class="call-group" key=${call.conversation_id}>
            <h3>${callHeading(call)}</h3>
            ${review
              ? html`<${ScoreCard} review=${review} fresh=${fresh.has(scoreKey(call))} />`
              : html`<${ScoreWait} call=${call} end=${end} live=${stillOn} />`}
            ${(call.jobs ?? []).length === 0 &&
            html`<p class="empty">${stillOn ? "No job saved in this call yet." : "No job saved in this call."}</p>`}
            ${(call.jobs ?? []).map((job) => {
              const key = jobKey(call, job);
              return html`<${JobCard} key=${`${key}:${job.status}`} call=${call} job=${job} fresh=${fresh.has(key)} />`;
            })}
          </div>
        `;
      })}
    </section>
  `;
}

function App() {
  const [pair, setPair] = useState(() => pickPair(AREAS));
  const [visit, setVisit] = useState({ state: "opening", problem: "" });
  const [left, setLeft] = useState(null);
  const [calls, setCalls] = useState([]);
  const [fresh, setFresh] = useState(() => new Set());
  const [announcement, setAnnouncement] = useState("");
  const [call, setCall] = useState({ phase: "idle", note: "" });
  const [mode, setMode] = useState("listening");
  const [seconds, setSeconds] = useState(0);
  // How each browser call made on this page ended, by the call's id: when, and whether it
  // ever connected.
  const [ends, setEnds] = useState({});
  const [busyHint, setBusyHint] = useState(false);
  // The phone code: phase none, robot, asking, shown or used; `code` from phoneCode();
  // `expired` once a shown code runs out; `note` a problem; `said` words for screen readers.
  const [code, setCode] = useState(NO_CODE);
  // Whether a call this page didn't make (a phone call, or one in another tab) may still be
  // on, and until when (for the board's "yet" words).
  const [otherCall, setOtherCall] = useState({ live: false, until: 0 });

  const visitBox = useRef(null);
  const callBox = useRef(null);
  const watcher = useRef(null);
  const conversation = useRef(null);
  const seen = useRef(null);
  /** The scores on the newest board (null before the first one). */
  const seenScores = useRef(null);
  /** ElevenLabs' id for the browser call this page started, until it's over (then ""). */
  const callId = useRef("");
  const startedAt = useRef(0);
  const reopened = useRef(false);
  const opening = useRef(null);
  const starting = useRef(false);
  const endedAt = useRef(0);
  const talkButton = useRef(null);
  const hangUpButton = useRef(null);
  const noCallsText = useRef(null);
  const lastPhase = useRef("idle");
  const codeBox = useRef(null);
  const phoneButton = useRef(null);
  const lastCodePhase = useRef("none");
  /** The phone calls on the newest board. */
  const phoneSeen = useRef(new Set());
  /** The shown code's digits and the phone calls on the board when it was handed out, until
   * its phone call shows up (then null). */
  const codeWatch = useRef(null);
  /** The calls this page has watched the board for, so each one is watched once. */
  const watchedCalls = useRef(new Set());
  /** Counts code requests; forgetCode counts one too, so a request still running then is dropped. */
  const codeRun = useRef(0);
  /** True while a code's robot check runs, so forgetCode can end it. */
  const codeCheckRunning = useRef(false);

  /** A new board from the server: the calls left, the calls, and which jobs are new. */
  function showBoard(answer) {
    const next = callsLeftFrom(answer);
    if (next) setLeft(next);
    if (!Array.isArray(answer?.calls)) return;
    const statuses = new Map();
    const fresher = [];
    for (const item of answer.calls) {
      for (const job of item.jobs ?? []) {
        const key = jobKey(item, job);
        statuses.set(key, job.status);
        if (seen.current && seen.current.get(key) !== job.status) {
          fresher.push({ key, job, changed: seen.current.has(key) });
        }
      }
    }
    seen.current = statuses;
    const scored = seenScores.current
      ? answer.calls.filter((item) => item.review && !seenScores.current.has(scoreKey(item)))
      : [];
    seenScores.current = scoreKeys(answer.calls);
    phoneSeen.current = phoneCallIds(answer.calls);
    const shown = codeWatch.current;
    const news = boardNews({
      calls: answer.calls,
      now: Date.now(),
      shown,
      watched: watchedCalls.current,
      left: next,
    });
    if (news.usedBy) {
      // The phone call this code started: the code was used.
      codeWatch.current = null;
      setCode((last) => {
        if (last.code?.code !== shown.code) return last;
        if (last.phase === "shown") return { ...last, phase: "used", note: "", said: CODE_USED_SAID };
        // A new code is being asked for: the used one stops showing as working.
        return last.wasShown ? { ...last, wasShown: false } : last;
      });
    }
    if (news.usedBy || news.codeOut) watcher.current.codeGone();
    // Calls that may still be on, or get their score, are watched: the phone call that just
    // used the code, and any that started in the last few minutes (the page was opened again
    // during a phone call, or right after a browser call).
    for (const item of news.watch) {
      watchedCalls.current.add(item.id);
      watcher.current.callCameIn(item.startedAt);
    }
    if (news.liveUntil > 0) {
      setOtherCall((last) => (last.live && last.until >= news.liveUntil ? last : { live: true, until: news.liveUntil }));
    }
    setCalls(answer.calls);
    if (fresher.length > 0 || scored.length > 0) {
      setFresh(new Set([...fresher.map((item) => item.key), ...scored.map(scoreKey)]));
      const said = fresher.slice(0, 1).map((item) => jobAnnouncement(item.job, item.changed));
      setAnnouncement([...said, ...scored.slice(0, 1).map((item) => scoreAnnouncement(item))].join(" "));
    }
  }

  /** Writes down how the browser call `id` ended. False when it was already over (the
   * library's "it ended" can come late): a newer call may be on or starting by now, and
   * nothing about that one may change. */
  function callOver(id, connected) {
    const at = Date.now();
    setEnds((last) => (last[id] ? last : { ...last, [id]: { at, connected } }));
    if (callId.current !== id) return false;
    callId.current = "";
    endedAt.current = at;
    conversation.current = null;
    return true;
  }

  /** Opens the visit. Only one opening runs at a time: asking while one runs gets the same
   * one. True when the visit is open. */
  function openVisit() {
    if (!opening.current) {
      opening.current = openVisitNow().finally(() => {
        opening.current = null;
      });
    }
    return opening.current;
  }

  /** The board if the ticket works, otherwise the robot check first and then the board. */
  async function openVisitNow() {
    setVisit({ state: "opening", problem: "" });
    const first = await ask("GET", "/api/board");
    if (first.ok) return visitOpened(first.data);
    if (first.status !== 401) return visitFailed(problemText(first.status, first.detail));
    let token;
    try {
      token = await visitCheck.token(visitBox.current);
    } catch {
      return visitFailed(ROBOT_PROBLEM);
    }
    const session = await ask("POST", "/api/session", { turnstile_token: token });
    if (!session.ok) return visitFailed(problemText(session.status, session.detail));
    // The new ticket is in a cookie now; the board only answers if the browser kept it.
    const board = await ask("GET", "/api/board");
    if (board.status === 401) return visitFailed(NO_COOKIE);
    if (!board.ok) return visitFailed(problemText(board.status, board.detail));
    return visitOpened(board.data);
  }

  function visitOpened(board) {
    showBoard(board);
    setVisit({ state: "ready", problem: "" });
    watcher.current.start();
    return true;
  }

  function visitFailed(problem) {
    setVisit({ state: "failed", problem });
    return false;
  }

  /** The ticket stopped working (it ran out, or the cookie was cleared): open a new visit,
   * once. A second loss in the same page shows the problem instead of trying forever.
   * True when a new visit is open. */
  async function visitLost() {
    if (opening.current) return opening.current;
    forgetCode();
    if (reopened.current) return visitFailed(problemText(401));
    reopened.current = true;
    return openVisit();
  }

  /** The ticket stopped working: a code asked for with it would start a call that counts
   * against the old visit and lands on the old visit's board, so the page lets it go. */
  function forgetCode() {
    codeRun.current += 1;
    codeWatch.current = null;
    watcher.current?.codeGone();
    // A code's robot check still open would keep both buttons waiting for it.
    if (codeCheckRunning.current) callCheck.stopWaiting();
    setCode((last) => (last.phase === "none" && !last.code ? last : { ...NO_CODE, note: CODE_GONE }));
  }

  useEffect(() => {
    watcher.current = new BoardWatcher({
      ask,
      onBoard: showBoard,
      onLost: visitLost,
      isHidden: () => document.hidden,
    });
    const backToTab = () => {
      if (!document.hidden) watcher.current.checkNow();
    };
    document.addEventListener("visibilitychange", backToTab);
    openVisit();
    // ElevenLabs' library (about 1 MB) starts loading right away, so it's usually there
    // before anyone taps Talk and the call starts without waiting for the download.
    loadScript(ELEVENLABS_SCRIPT).catch(() => {});
    const hangUpOnLeave = () => conversation.current?.endSession();
    window.addEventListener("pagehide", hangUpOnLeave);
    return () => {
      document.removeEventListener("visibilitychange", backToTab);
      window.removeEventListener("pagehide", hangUpOnLeave);
    };
  }, []);

  // Keyboard and screen reader users keep their place when Talk becomes Hang up and back.
  useEffect(() => {
    const before = lastPhase.current;
    lastPhase.current = call.phase;
    const lost = !document.activeElement || document.activeElement === document.body;
    if (call.phase === "live" && lost) hangUpButton.current?.focus();
    if (call.phase === "idle" && before !== "idle" && lost) {
      (talkButton.current ?? noCallsText.current)?.focus();
    }
  }, [call.phase]);

  useEffect(() => {
    if (call.phase !== "live") return undefined;
    const timer = setInterval(() => setSeconds((Date.now() - startedAt.current) / 1000), 1000);
    return () => clearInterval(timer);
  }, [call.phase]);

  useEffect(() => {
    if (call.phase !== "connecting") {
      setBusyHint(false);
      return undefined;
    }
    const timer = setTimeout(() => setBusyHint(true), BUSY_HINT_MS);
    return () => clearTimeout(timer);
  }, [call.phase]);

  // A shown code runs out on the page when it runs out on the server.
  useEffect(() => {
    const shown = code.code;
    if (code.phase !== "shown" || code.expired || !shown) return undefined;
    const timer = setTimeout(() => {
      setCode((last) =>
        last.phase === "shown" && last.code === shown
          ? { ...last, expired: true, said: "Your phone code ran out." }
          : last,
      );
    }, Math.max(0, shown.expiresAt - Date.now()));
    return () => clearTimeout(timer);
  }, [code]);

  // A call that came in counts as on (for the board's words) until it must be over.
  useEffect(() => {
    if (!otherCall.live) return undefined;
    const until = otherCall.until;
    const timer = setTimeout(() => {
      setOtherCall((last) => (last.until === until ? { live: false, until } : last));
    }, Math.max(0, until - Date.now()));
    return () => clearTimeout(timer);
  }, [otherCall]);

  // Keyboard and screen reader users keep their place when the phone button becomes the code.
  useEffect(() => {
    const before = lastCodePhase.current;
    lastCodePhase.current = code.phase;
    const lost = !document.activeElement || document.activeElement === document.body;
    if (!lost || before === code.phase) return;
    if (code.phase === "shown") codeBox.current?.focus();
    else if (code.phase === "none") phoneButton.current?.focus();
  }, [code.phase]);

  async function startCall() {
    if (starting.current || call.phase !== "idle" || !canCall(left)) return;
    if (code.phase === "robot" || code.phase === "asking") return;
    if (Date.now() - endedAt.current < AFTER_HANG_UP_MS) return;
    starting.current = true;
    try {
      await placeCall();
    } finally {
      starting.current = false;
    }
  }

  async function placeCall() {
    setCall({ phase: "microphone", note: "" });

    // 1. The microphone first: saying no here never uses up a call.
    let microphone;
    try {
      if (!navigator.mediaDevices?.getUserMedia || !window.RTCPeerConnection) {
        throw Object.assign(new Error("No calls in this browser"), { name: "Unsupported" });
      }
      microphone = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (error) {
      setCall({ phase: "idle", note: microphoneProblem(error?.name) });
      return;
    }

    let connected = false;
    let after = null;
    let id = "";
    try {
      // 2. ElevenLabs' library, before anything counts: if it can't load, no call is used.
      try {
        await loadScript(ELEVENLABS_SCRIPT);
      } catch {
        setCall({ phase: "idle", note: NOT_LOADED });
        return;
      }
      const client = window.ElevenLabsClient?.Conversation;
      if (typeof client?.startSession !== "function") {
        setCall({ phase: "idle", note: NOT_LOADED });
        return;
      }

      // 3. A fresh robot check, made for starting a call.
      setCall({ phase: "robot", note: "" });
      let token;
      try {
        token = await callCheck.token(callBox.current);
      } catch {
        setCall({ phase: "idle", note: ROBOT_PROBLEM });
        return;
      }

      // 4. The pass for this one call. The server counts the call before handing it out.
      setCall({ phase: "pass", note: "" });
      const answer = await ask("POST", "/api/token", { turnstile_token: token }, PASS_MS);
      if (!answer.ok) {
        if (answer.status === 401) {
          setCall({ phase: "idle", note: "" });
          if (await visitLost()) setCall({ phase: "idle", note: VISIT_RENEWED });
        } else {
          // The calls left may have changed (409), or the answer was lost on the way (0).
          watcher.current.checkNow();
          setCall({ phase: "idle", note: problemText(answer.status, answer.detail) });
        }
        return;
      }
      after = callsLeftFrom(answer.data);
      if (after) setLeft(after);
      const pass = callPass(answer.data);
      if (!pass) {
        setCall({ phase: "idle", note: problemText(500) });
        return;
      }

      id = String(answer.data.conversation_id ?? "");
      callId.current = id;
      watchedCalls.current.add(id); // its own start and end set how long it's watched

      // 5. The call itself, through ElevenLabs' library.
      setCall({ phase: "connecting", note: "" });
      watcher.current.callStarted();
      conversation.current = await client.startSession({
        ...pass,
        connectionType: "webrtc",
        workletPaths: { rawAudioProcessor: AUDIO_HELPER },
        onConnect: () => {
          connected = true;
          startedAt.current = Date.now();
          setSeconds(0);
          setMode("listening");
          setCall({ phase: "live", note: "" });
        },
        onModeChange: ({ mode: next }) => setMode(next),
        onDisconnect: (details) => {
          if (!connected || !callOver(id, true)) return;
          setCall({ phase: "idle", note: endedText(details) });
          watcher.current.callEnded();
        },
        onError: (message) => console.warn("Call problem:", message),
      });
    } catch (error) {
      console.warn("The call didn't start:", error);
      callOver(id, connected);
      if (!connected) {
        // The library gives up after 30 seconds when no agent joins (both lines busy).
        const busy = String(error?.message ?? "").includes("agent to join");
        setCall({ phase: "idle", note: failedCallText(busy, after) });
      }
      watcher.current.callEnded();
    } finally {
      // ElevenLabs' library opened its own microphone, so ours can stop.
      for (const track of microphone.getTracks()) track.stop();
    }
  }

  async function getCode() {
    if (starting.current || call.phase !== "idle" || !canCall(left)) return;
    starting.current = true;
    try {
      await askForCode();
    } finally {
      starting.current = false;
    }
  }

  async function askForCode() {
    codeRun.current += 1;
    const run = codeRun.current;
    // On a problem, what was there before comes back: a code that still works stays, and
    // a shown code whose phone call came in meanwhile comes back as used.
    const before = { ...code, note: "", said: "" };
    // The shown code's phone call came in meanwhile when showBoard stopped watching for it.
    const restore = (note) => setCode(codeAfterProblem(before, codeWatch.current === null, note));
    // While asking, a code that still works stays on the page (the visitor may be typing it).
    const wasShown = before.phase === "shown" && !before.expired;
    setCode({ ...before, phase: "robot", wasShown });

    // 1. A fresh robot check, made for starting a call: a code starts one.
    let token;
    codeCheckRunning.current = true;
    try {
      token = await callCheck.token(callBox.current);
    } catch {
      if (codeRun.current === run) restore(ROBOT_PROBLEM);
      return;
    } finally {
      codeCheckRunning.current = false;
    }
    // The visit was opened again meanwhile: forgetCode already told the visitor.
    if (codeRun.current !== run) return;

    // 2. The code. The server hands back the visitor's code that still works, or a new one.
    setCode({ ...before, phase: "asking", wasShown });
    const answer = await ask("POST", "/api/code", { turnstile_token: token });
    // Here too: the answer may belong to the old visit, so it's dropped.
    if (codeRun.current !== run) return;
    if (!answer.ok) {
      if (answer.status === 401) {
        await visitLost();
      } else {
        // The calls left may have changed (409), or the answer was lost on the way (0).
        watcher.current.checkNow();
        restore(problemText(answer.status, answer.detail));
      }
      return;
    }
    const next = phoneCode(answer.data);
    if (!next) {
      restore(problemText(500));
      return;
    }
    // The server gives back the code that still works, so "Get a new code" can bring the same one.
    const same = before.phase === "shown" && !before.expired && before.code?.code === next.code;
    codeWatch.current = { code: next.code, before: new Set(phoneSeen.current) };
    setCode({ phase: "shown", code: next, expired: false, note: same ? SAME_CODE : "", said: "" });
    watcher.current.codeShown(next.expiresAt);
  }

  async function hangUp() {
    const live = conversation.current;
    const id = callId.current;
    if (!live) return;
    setCall({ phase: "ending", note: "" });
    try {
      await live.endSession();
    } catch (error) {
      console.warn("Hanging up failed:", error);
      if (!callOver(id, true)) return;
      setCall({ phase: "idle", note: endedText({ reason: "user" }) });
      watcher.current.callEnded();
    }
  }

  return html`
    <${RobotBox} boxRef=${visitBox} />
    <${HowTo} pair=${pair} onSuggest=${() => setPair((last) => pickPair(AREAS, Math.random, last))} />
    <${CallPanel}
      visit=${visit}
      left=${left}
      call=${call}
      mode=${mode}
      seconds=${seconds}
      busyHint=${busyHint}
      onTalk=${startCall}
      onHangUp=${hangUp}
      onRetryVisit=${() => {
        reopened.current = false;
        openVisit();
      }}
      callBox=${callBox}
      talkButton=${talkButton}
      hangUpButton=${hangUpButton}
      noCallsText=${noCallsText}
      codeBusy=${code.phase === "robot" || code.phase === "asking"}
      phone=${html`<${PhonePanel}
        code=${code}
        left=${left}
        call=${call}
        visit=${visit}
        onGetCode=${getCode}
        codeBox=${codeBox}
        phoneButton=${phoneButton}
      />`}
    />
    <${Board}
      calls=${calls}
      fresh=${fresh}
      ends=${ends}
      live=${otherCall.live || ["connecting", "live", "ending"].includes(call.phase)}
    />
    <p class="sr-only" aria-live="polite">${announcement}</p>
  `;
}

render(html`<${App} />`, document.getElementById("demo"));
