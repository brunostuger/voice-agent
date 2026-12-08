// Tests for the demo page's robot check (web/robot.js), with a fake Turnstile and fake
// timers. Run them with: node --test tests/web/
import assert from "node:assert/strict";
import { test } from "node:test";

import { RobotCheck } from "../../web/robot.js";

/** A fake Turnstile that remembers every widget it draws and every one taken away. */
function fakeTurnstile() {
  let next = 1;
  return {
    widgets: new Map(),
    removed: [],
    executed: [],
    render(box, options) {
      const id = `widget-${next++}`;
      this.widgets.set(id, { box, options });
      return id;
    },
    execute(id) {
      this.executed.push(id);
    },
    remove(id) {
      this.removed.push(id);
      this.widgets.delete(id);
    },
    /** Cloudflare answers for this widget. */
    pass(id, token) {
      this.widgets.get(id).options.callback(token);
    },
    fail(id, code) {
      this.widgets.get(id).options["error-callback"](code);
    },
  };
}

/** Timers that only run when the test says so. */
function fakeTimers() {
  let next = 1;
  const pending = new Map();
  return {
    pending,
    setTimeout(fn, ms) {
      const id = next++;
      pending.set(id, { fn, ms });
      return id;
    },
    clearTimeout(id) {
      pending.delete(id);
    },
    /** Runs every timer that's due within `ms`. */
    run(ms = 0) {
      for (const [id, timer] of [...pending.entries()]) {
        if (timer.ms <= ms) {
          pending.delete(id);
          timer.fn();
        }
      }
    },
  };
}

function setUp(action = "call") {
  const turnstile = fakeTurnstile();
  const timers = fakeTimers();
  const check = new RobotCheck(action, {
    siteKey: "site-key",
    load: async () => {},
    turnstile: () => turnstile,
    timeoutMs: 90_000,
    timers,
  });
  return { turnstile, timers, check };
}

/** Lets the check's own `await this.load()` finish, so its widget is drawn. */
const drawn = () => new Promise((resolve) => setImmediate(resolve));

/** Fails after a second instead of waiting forever for a promise that never settles. */
function soon(promise) {
  let timer;
  const never = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error("It never finished")), 1000);
  });
  return Promise.race([promise, never]).finally(() => clearTimeout(timer));
}

test("a check is made for its own action and hands over Cloudflare's token", async () => {
  const { turnstile, check } = setUp("visit");
  const token = check.token("box");
  await drawn();
  const [[id, widget]] = turnstile.widgets;
  assert.equal(widget.box, "box");
  assert.equal(widget.options.action, "visit");
  assert.equal(widget.options.sitekey, "site-key");
  assert.equal(widget.options.execution, "execute");
  assert.equal(widget.options.appearance, "interaction-only");
  assert.deepEqual(turnstile.executed, [id]);
  turnstile.pass(id, "token-1");
  assert.equal(await token, "token-1");
});

test("the widget leaves the page once its token is in, so no 'Success!' box stays behind", async () => {
  const { turnstile, timers, check } = setUp();
  const token = check.token("box");
  await drawn();
  turnstile.pass("widget-1", "token-1");
  await token;
  // Not from inside Turnstile's own callback: a moment later.
  assert.deepEqual(turnstile.removed, []);
  timers.run();
  assert.deepEqual(turnstile.removed, ["widget-1"]);
  assert.equal(turnstile.widgets.size, 0);
});

test("the next check draws a fresh widget instead of reusing the old one", async () => {
  const { turnstile, timers, check } = setUp();
  const first = check.token("box");
  await drawn();
  turnstile.pass("widget-1", "token-1");
  await first;
  timers.run();
  const second = check.token("box");
  await drawn();
  assert.deepEqual([...turnstile.widgets.keys()], ["widget-2"]);
  turnstile.pass("widget-2", "token-2");
  assert.equal(await second, "token-2");
  timers.run();
  assert.deepEqual(turnstile.removed, ["widget-1", "widget-2"]);
});

test("a failed check, or one that takes too long, also leaves the page", async () => {
  const { turnstile, timers, check } = setUp();
  const failing = check.token("box");
  await drawn();
  turnstile.fail("widget-1", "600010");
  await assert.rejects(failing, /Turnstile error 600010/);
  timers.run();
  assert.deepEqual(turnstile.removed, ["widget-1"]);

  const slow = check.token("box");
  await drawn();
  timers.run(90_000);
  await assert.rejects(slow, /took too long/);
  timers.run();
  assert.deepEqual(turnstile.removed, ["widget-1", "widget-2"]);
});

test("a newer check ends the one still waiting, and the old widget's late answer is ignored", async () => {
  const { turnstile, timers, check } = setUp();
  const old = assert.rejects(check.token("box"), /A newer check started/);
  await drawn();
  const newer = check.token("box");
  await drawn();
  await soon(old);
  assert.deepEqual(turnstile.removed, ["widget-1"]);
  // A late answer from the removed widget can't stand in for the new one.
  check.settle("widget-1", "old-token", null);
  turnstile.pass("widget-2", "new-token");
  assert.equal(await newer, "new-token");
  timers.run();
  assert.deepEqual(turnstile.removed, ["widget-1", "widget-2"]);
});

test("a widget Turnstile already dropped still lets the newer check run", async () => {
  const { turnstile, check } = setUp();
  turnstile.remove = () => {
    throw new Error("no such widget");
  };
  const old = assert.rejects(check.token("box"), /A newer check started/);
  await drawn();
  const newer = check.token("box");
  await drawn();
  await soon(old);
  assert.ok(turnstile.widgets.has("widget-2"));
  turnstile.pass("widget-2", "new-token");
  assert.equal(await newer, "new-token");
});

test("a check that can't run fails at once and leaves the page", async () => {
  const { turnstile, timers, check } = setUp();
  turnstile.execute = () => {
    throw new Error("Turnstile isn't ready");
  };
  await assert.rejects(check.token("box"), /isn't ready/);
  assert.equal(check.waiting, null);
  assert.equal(timers.pending.size, 1); // only the removal, no 90-second timer left
  timers.run();
  assert.deepEqual(turnstile.removed, ["widget-1"]);
});

test("a check that can't start says so", async () => {
  const noTurnstile = new RobotCheck("call", {
    siteKey: "site-key",
    load: async () => {},
    turnstile: () => undefined,
    timeoutMs: 90_000,
    timers: fakeTimers(),
  });
  await assert.rejects(noTurnstile.token("box"), /didn't start/);

  const notLoaded = new RobotCheck("call", {
    siteKey: "site-key",
    load: async () => {
      throw new Error("challenges.cloudflare.com didn't load");
    },
    turnstile: () => fakeTurnstile(),
    timeoutMs: 90_000,
    timers: fakeTimers(),
  });
  await assert.rejects(notLoaded.token("box"), /didn't load/);
});
