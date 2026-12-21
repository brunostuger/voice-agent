// The live board's timing: when the demo page asks the server for the visitor's board.
//
// - Nothing until the visit is open (start; opening the visit already fetched the board),
//   and nothing again after the ticket stops working (the page opens a new visit first).
// - Every 2 seconds while a call is on (callStarted), then for 2 minutes after it ends
//   (callEnded), then not at all until the next call.
// - Every 2 seconds while a phone code is shown, until a minute after it runs out
//   (codeShown) or until it's used or dropped (codeGone), so the phone call shows up on
//   the board as soon as it comes in. A phone call is watched like a call that never says
//   when it ends: 8 minutes from its start (phoneCallCameIn).
// - Once whenever the visitor comes back to the tab (checkNow).
// - Never two requests at once, at least a minute's pause after "too many requests", and a
//   longer wait after each failure (see nextPoll in logic.js).
//
// The network, the clock, the timers and "is the tab hidden" come in from outside, so
// tests/web/ can run it with fakes.

import { AFTER_CALL_MS, AFTER_CODE_MS, LONGEST_CALL_SECONDS, nextPoll } from "./logic.js";

/** How long the page keeps asking after a call starts, in case it never hears the end. */
const LONGEST_WATCH_MS = (LONGEST_CALL_SECONDS + 60) * 1000 + AFTER_CALL_MS;

export class BoardWatcher {
  constructor({ ask, onBoard, onLost, now = Date.now, timers = globalThis, isHidden = () => false }) {
    this.ask = ask;
    this.onBoard = onBoard;
    this.onLost = onLost;
    this.now = now;
    this.timers = timers;
    this.isHidden = isHidden;
    this.open = false;
    // Asking every 2 seconds runs until the latest of these: one for a browser call, one for
    // a shown phone code, one for phone calls that may still be on. Kept apart, so one
    // ending can't cut another short.
    this.callUntil = 0;
    this.codeUntil = 0;
    this.phoneCallUntil = 0;
    this.notBefore = 0;
    this.failures = 0;
    this.timer = null;
    this.busy = false;
    this.again = false;
    this.visit = 0;
  }

  /** Until when the board is asked for every 2 seconds. */
  get fastUntil() {
    return Math.max(this.callUntil, this.codeUntil, this.phoneCallUntil);
  }

  /** The visit is open (and its board already fetched): the board may be asked for again.
   * If a call is still on, the 2-second asking goes on. */
  start() {
    this.open = true;
    this.visit += 1;
    if (this.now() < this.fastUntil) this.checkNow();
  }

  /** A call is starting: ask every 2 seconds until it ends (at most 8 minutes). */
  callStarted() {
    this.callUntil = this.now() + LONGEST_WATCH_MS;
    this.checkNow();
  }

  /** The call ended (or never started): keep asking every 2 seconds for 2 more minutes. */
  callEnded() {
    this.callUntil = this.now() + AFTER_CALL_MS;
    this.checkNow();
  }

  /** A phone code is on the page until `expiresAt` (on this clock): ask every 2 seconds
   * until a minute after that, in case the code was typed at the last moment. */
  codeShown(expiresAt) {
    this.codeUntil = expiresAt + AFTER_CODE_MS;
    this.checkNow();
  }

  /** The code was used (its phone call is watched instead) or dropped: stop watching for it. */
  codeGone() {
    this.codeUntil = 0;
  }

  /** A phone call that started at `startedAt` (on this clock) is on the board. The page never
   * hears when a phone call ends, so it's watched like a call that never says it ended,
   * counted from its start. A start in the future (the clocks disagree) counts as now. */
  phoneCallCameIn(startedAt = this.now()) {
    const until = Math.min(this.now(), startedAt) + LONGEST_WATCH_MS;
    this.phoneCallUntil = Math.max(this.phoneCallUntil, until);
    this.checkNow();
  }

  /** Ask now, or as soon as the server allows it again. */
  checkNow() {
    if (!this.open) return;
    if (this.busy) {
      this.again = true;
      return;
    }
    this.later(Math.max(0, this.notBefore - this.now()));
  }

  later(ms) {
    this.timers.clearTimeout(this.timer);
    this.timer = this.timers.setTimeout(() => this.check(), ms);
  }

  async check() {
    this.timer = null;
    if (!this.open) return;
    this.busy = true;
    const visit = this.visit;
    const answer = await this.ask("GET", "/api/board");
    this.busy = false;
    if (answer.status === 401 && visit !== this.visit) {
      // Sent with the old ticket, before the visit reopened: the new ticket is fine.
      this.checkNow();
      return;
    }
    if (answer.ok) {
      this.failures = 0;
      this.notBefore = 0;
      this.onBoard(answer.data);
    } else if (answer.status === 401) {
      // The ticket stopped working: stop until the page has opened a new visit.
      this.open = false;
      this.again = false;
      this.onLost();
      return;
    } else if (answer.status === 429) {
      this.notBefore = this.now() + Math.max(answer.retryAfter, 60) * 1000;
    } else {
      this.failures += 1;
    }
    const wait = nextPoll({
      now: this.now(),
      fastUntil: this.fastUntil,
      hidden: this.isHidden(),
      status: answer.ok ? 200 : answer.status,
      failures: this.failures,
      retryAfterSeconds: answer.retryAfter,
    });
    const again = this.again;
    this.again = false;
    if (wait !== null) this.later(wait);
    else if (again) this.later(Math.max(0, this.notBefore - this.now()));
  }
}
