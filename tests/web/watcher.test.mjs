// Tests for when the demo page asks for the live board (web/watcher.js), with a fake clock,
// fake timers and a fake server. Run them with: node --test tests/web/
import assert from "node:assert/strict";
import { test } from "node:test";

import { AFTER_CALL_MS, AFTER_CODE_MS, FAST_POLL_MS } from "../../web/logic.js";
import { BoardWatcher } from "../../web/watcher.js";

/** A fake clock and timers: time only moves when the test says so. */
function fakeTime() {
  let now = 0;
  let next = 1;
  const pending = new Map();
  return {
    now: () => now,
    timers: {
      setTimeout(fn, ms) {
        const id = next++;
        pending.set(id, { fn, at: now + ms });
        return id;
      },
      clearTimeout(id) {
        pending.delete(id);
      },
    },
    pending,
    /** Moves the clock to the next timer and runs it. False when nothing is waiting. */
    async step() {
      if (pending.size === 0) return false;
      const [id, timer] = [...pending.entries()].sort((a, b) => a[1].at - b[1].at)[0];
      pending.delete(id);
      now = Math.max(now, timer.at);
      await timer.fn();
      return true;
    },
    advance(ms) {
      now += ms;
    },
  };
}

function setUp(answers = () => ({ ok: true, status: 200, data: { calls: [] }, retryAfter: 0 })) {
  const time = fakeTime();
  const asked = [];
  const boards = [];
  let lost = 0;
  let hidden = false;
  const watcher = new BoardWatcher({
    ask: async (method, path) => {
      asked.push(time.now());
      assert.equal(method, "GET");
      assert.equal(path, "/api/board");
      return answers(asked.length);
    },
    onBoard: (data) => boards.push(data),
    onLost: () => {
      lost += 1;
    },
    now: time.now,
    timers: time.timers,
    isHidden: () => hidden,
  });
  return {
    time,
    asked,
    boards,
    watcher,
    lost: () => lost,
    hide: (value) => {
      hidden = value;
    },
  };
}

/** Runs every timer that fires before `until` (in fake milliseconds). */
async function runUntil(time, until) {
  while (time.pending.size > 0) {
    const soonest = Math.min(...[...time.pending.values()].map((timer) => timer.at));
    if (soonest > until) break;
    await time.step();
  }
}

test("nothing is asked before the visit is open; a call that ended keeps its 2 minutes", async () => {
  const { time, asked, watcher } = setUp();
  watcher.checkNow();
  watcher.callEnded();
  assert.equal(time.pending.size, 0);
  watcher.start();
  await runUntil(time, 60 * 60_000);
  // Opening the visit fetched the board itself. The 2 minutes after a call are kept, since a
  // ticket can stop working in the middle of a call and the call goes on while it reopens.
  assert.ok(asked.length >= 1 && asked.at(-1) <= AFTER_CALL_MS, `${asked.length} asks`);
  assert.equal(time.pending.size, 0);
});

test("with no call, opening the visit asks nothing more", async () => {
  const { time, asked, watcher } = setUp();
  watcher.start();
  await runUntil(time, 60 * 60_000);
  assert.equal(asked.length, 0);
  watcher.checkNow();
  await runUntil(time, 61 * 60_000);
  assert.equal(asked.length, 1, "coming back to the tab asks once");
});

test("during a call every 2 seconds, then for 2 minutes after it ends, then nothing", async () => {
  const { time, asked, watcher } = setUp();
  watcher.start();
  await runUntil(time, 0);
  watcher.callStarted();
  await runUntil(time, 30_000);
  const duringCall = asked.filter((at) => at > 0 && at <= 30_000);
  assert.ok(duringCall.length >= 14, `${duringCall.length} asks in the first 30 seconds`);
  assert.ok(duringCall.every((at, i) => i === 0 || at - duringCall[i - 1] === FAST_POLL_MS));

  // A short call: it ends at 30 seconds, so the page stops 2 minutes later, not 8.
  time.advance(0);
  watcher.callEnded();
  await runUntil(time, 60 * 60_000);
  const last = asked.at(-1);
  assert.ok(last <= 30_000 + AFTER_CALL_MS, `last ask at ${last} ms`);
  assert.ok(last >= 30_000 + AFTER_CALL_MS - FAST_POLL_MS, `last ask at ${last} ms`);
  assert.equal(time.pending.size, 0);
});

test("a call that never hears its end still stops after about 8 minutes", async () => {
  const { time, asked, watcher } = setUp();
  watcher.start();
  watcher.callStarted();
  await runUntil(time, 60 * 60_000);
  assert.ok(asked.at(-1) <= 8 * 60_000, `last ask at ${asked.at(-1)} ms`);
  assert.ok(asked.at(-1) >= 8 * 60_000 - FAST_POLL_MS, `last ask at ${asked.at(-1)} ms`);
  assert.equal(time.pending.size, 0);
});

test("a ticket that stops working stops the asking until the visit opens again", async () => {
  const { time, asked, watcher, lost } = setUp((n) =>
    n === 3 ? { ok: false, status: 401, data: null, retryAfter: 0 } : { ok: true, status: 200, data: {}, retryAfter: 0 },
  );
  watcher.start();
  watcher.callStarted();
  await runUntil(time, 60_000);
  assert.equal(asked.length, 3);
  assert.equal(lost(), 1);
  watcher.checkNow();
  watcher.callEnded();
  assert.equal(time.pending.size, 0, "nothing while the visit reopens");
  watcher.start();
  await runUntil(time, 70_000);
  assert.ok(asked.length > 3, "asking again once the visit is open");
});

test("after too many requests it waits at least a minute, even when a call starts", async () => {
  const { time, asked, watcher } = setUp((n) =>
    n === 2 ? { ok: false, status: 429, data: null, retryAfter: 60 } : { ok: true, status: 200, data: {}, retryAfter: 0 },
  );
  watcher.start();
  watcher.callStarted();
  await runUntil(time, 2_000);
  assert.equal(asked.length, 2);
  watcher.callStarted();
  watcher.checkNow();
  await runUntil(time, 59_000);
  assert.equal(asked.length, 2, "no ask inside the minute");
  await runUntil(time, 62_000);
  assert.equal(asked.length, 3);
});

test("failures wait longer each time", async () => {
  const { time, asked, watcher } = setUp(() => ({ ok: false, status: 503, data: null, retryAfter: 0 }));
  watcher.start();
  watcher.callStarted();
  await runUntil(time, 70_000);
  const gaps = asked.slice(1, 7).map((at, i) => at - asked[i]);
  assert.deepEqual(gaps, [2000, 4000, 8000, 16000, 30000, 30000].slice(0, gaps.length));
});

test("a hidden tab stops the asking, and coming back asks once", async () => {
  const { time, asked, watcher, hide } = setUp();
  watcher.start();
  watcher.callStarted();
  await runUntil(time, 4_000);
  hide(true);
  await runUntil(time, 60_000);
  const whileHidden = asked.length;
  assert.equal(time.pending.size, 0);
  hide(false);
  watcher.checkNow();
  await time.step();
  assert.equal(asked.length, whileHidden + 1, "coming back asks once");
});

test("a 401 from a request sent before the visit reopened is ignored", async () => {
  let release;
  const time = fakeTime();
  let lost = 0;
  let answers = 0;
  const watcher = new BoardWatcher({
    ask: () => {
      answers += 1;
      if (answers > 1) return Promise.resolve({ ok: true, status: 200, data: {}, retryAfter: 0 });
      return new Promise((resolve) => {
        release = () => resolve({ ok: false, status: 401, data: null, retryAfter: 0 });
      });
    },
    onBoard: () => {},
    onLost: () => {
      lost += 1;
    },
    now: time.now,
    timers: time.timers,
  });
  watcher.start();
  watcher.callStarted();
  const first = time.step(); // sent with the old ticket
  watcher.start(); // meanwhile the page opened a new visit
  release();
  await first;
  assert.equal(lost, 0, "the old ticket's 401 doesn't close the new visit");
  await time.step();
  assert.equal(answers, 2, "and the asking goes on");
});

test("while a phone code works, every 2 seconds, until a minute after it runs out", async () => {
  const { time, asked, watcher } = setUp();
  watcher.start();
  watcher.codeShown(600_000);
  await runUntil(time, 60 * 60_000);
  assert.ok(asked.length >= 300, `${asked.length} asks`);
  assert.ok(asked.every((at, i) => i === 0 || at - asked[i - 1] === FAST_POLL_MS));
  const last = asked.at(-1);
  assert.ok(last <= 600_000 + AFTER_CODE_MS && last > 600_000 + AFTER_CODE_MS - 2 * FAST_POLL_MS, `last at ${last}`);
});

test("a code's phone call is watched for about 8 minutes, then nothing", async () => {
  const { time, asked, watcher } = setUp();
  watcher.start();
  watcher.codeShown(600_000);
  await runUntil(time, 100_000);
  // The page sees the call that used the code: the code's own watching stops.
  watcher.codeGone();
  watcher.phoneCallCameIn();
  await runUntil(time, 60 * 60_000);
  const last = asked.at(-1);
  // The phone call's end is never heard: 5 minutes, a minute's margin and 2 minutes after.
  assert.ok(last > 100_000 + 7 * 60_000 && last <= 100_000 + 8 * 60_000, `last at ${last}`);
});

test("a dropped code stops its watching", async () => {
  const { time, asked, watcher } = setUp();
  watcher.start();
  watcher.codeShown(600_000);
  await runUntil(time, 30_000);
  watcher.codeGone();
  await runUntil(time, 60 * 60_000);
  assert.ok(asked.at(-1) <= 30_000 + FAST_POLL_MS, `last at ${asked.at(-1)}`);
});

test("a phone call is watched from its start, and never cuts a later watch short", async () => {
  const { time, asked, watcher } = setUp();
  watcher.start();
  time.advance(10 * 60_000);
  // Found by a page opened again 5 minutes into the call: 3 more minutes of watching.
  watcher.phoneCallCameIn(5 * 60_000);
  await runUntil(time, 60 * 60_000);
  const last = asked.at(-1);
  assert.ok(last > 12 * 60_000 && last <= 13 * 60_000, `last at ${last}`);

  // A start in the future (the clocks disagree) counts as now, and an older call found
  // later doesn't shorten the newer call's watch.
  const second = setUp();
  second.watcher.start();
  second.time.advance(60_000);
  second.watcher.phoneCallCameIn(10 * 60_000);
  second.watcher.phoneCallCameIn(0);
  await runUntil(second.time, 60 * 60_000);
  const end = second.asked.at(-1);
  assert.ok(end > 60_000 + 7 * 60_000 && end <= 60_000 + 8 * 60_000, `last at ${end}`);
});

test("a browser call that ends doesn't cut the phone code's watching short", async () => {
  const { time, asked, watcher } = setUp();
  watcher.start();
  watcher.codeShown(600_000);
  watcher.callStarted();
  await runUntil(time, 30_000);
  watcher.callEnded();
  await runUntil(time, 60 * 60_000);
  assert.ok(asked.at(-1) > 600_000, `last at ${asked.at(-1)}`);
});

test("never two requests at once", async () => {
  let release;
  const time = fakeTime();
  let inFlight = 0;
  let most = 0;
  const watcher = new BoardWatcher({
    ask: () => {
      inFlight += 1;
      most = Math.max(most, inFlight);
      return new Promise((resolve) => {
        release = () => {
          inFlight -= 1;
          resolve({ ok: true, status: 200, data: {}, retryAfter: 0 });
        };
      });
    },
    onBoard: () => {},
    onLost: () => {},
    now: time.now,
    timers: time.timers,
  });
  watcher.start();
  watcher.callStarted();
  const first = time.step();
  watcher.checkNow();
  watcher.callEnded();
  watcher.checkNow();
  assert.equal(time.pending.size, 0, "a second ask waits for the first");
  release();
  await first;
  assert.equal(most, 1);
  assert.equal(time.pending.size, 1, "then one more ask is planned");
});
