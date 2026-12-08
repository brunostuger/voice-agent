// Cloudflare's robot check (Turnstile) on the demo page: one check for one action,
// "visit" (opening a visit) or "call" (starting a call). The server refuses a token made
// for the other action, and each token works only once.
//
// Every check draws a fresh widget and takes it off the page as soon as it's done. Often
// nobody sees it, but Cloudflare sometimes asks "Verify you are human", and then the box
// would otherwise stay on the page showing "Success!" long after it was needed.
//
// Loading Turnstile's script, Turnstile itself and the timers come in from outside, so
// tests/web/ can run this with fakes.

export class RobotCheck {
  constructor(action, { siteKey, load, turnstile, timeoutMs, timers = globalThis }) {
    this.action = action;
    this.siteKey = siteKey;
    this.load = load;
    this.turnstile = turnstile;
    this.timeoutMs = timeoutMs;
    this.timers = timers;
    this.waiting = null;
  }

  /** A fresh token for this action. Throws when the check fails, times out or can't start. */
  async token(box) {
    await this.load();
    const turnstile = this.turnstile();
    if (!turnstile) throw new Error("Turnstile didn't start");
    this.stopWaiting();
    // Set once render returns; a callback that came before that is ignored by settle.
    let widget = null;
    widget = turnstile.render(box, {
      sitekey: this.siteKey,
      action: this.action,
      execution: "execute",
      appearance: "interaction-only",
      retry: "never",
      "refresh-expired": "never",
      "refresh-timeout": "never",
      callback: (token) => this.settle(widget, token, null),
      "error-callback": (code) => {
        this.settle(widget, null, new Error(`Turnstile error ${code}`));
        return true;
      },
      "timeout-callback": () => this.settle(widget, null, new Error("Turnstile timed out")),
    });
    if (typeof widget !== "string") throw new Error("Turnstile didn't show the check");
    return new Promise((resolve, reject) => {
      const timer = this.timers.setTimeout(
        () => this.settle(widget, null, new Error("Turnstile took too long")),
        this.timeoutMs,
      );
      this.waiting = { widget, turnstile, resolve, reject, timer };
      try {
        turnstile.execute(widget);
      } catch (error) {
        this.settle(widget, null, error);
      }
    });
  }

  /** The check with this widget is done: hand over its token or its error, then take the
   * widget off the page. Anything from an older widget is ignored. */
  settle(widget, token, error) {
    const waiting = this.waiting;
    if (!waiting || waiting.widget !== widget) return;
    this.waiting = null;
    this.timers.clearTimeout(waiting.timer);
    if (error) waiting.reject(error);
    else waiting.resolve(token);
    // Turnstile may still be inside its own callback here, so the widget goes a moment later.
    this.timers.setTimeout(() => removeWidget(waiting), 0);
  }

  /** A newer check is starting: the one still waiting fails and its widget goes at once. */
  stopWaiting() {
    const waiting = this.waiting;
    if (!waiting) return;
    this.waiting = null;
    this.timers.clearTimeout(waiting.timer);
    waiting.reject(new Error("A newer check started"));
    removeWidget(waiting);
  }
}

/** Takes a widget off the page. One Turnstile already dropped is fine: nothing to do. */
function removeWidget({ turnstile, widget }) {
  try {
    turnstile.remove(widget);
  } catch {
    // Already gone.
  }
}
