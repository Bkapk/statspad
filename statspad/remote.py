# SPDX-License-Identifier: AGPL-3.0-or-later
"""Remote page: the iPad as the PC's trackpad.

Safety rules, all enforced here on the PC (the page can't skip them):
* Off by default. Input is refused unless the Remote switch on the page was turned on (a message from a
  paired screen with the remote permission), and it turns itself off after N minutes without input (Settings, 1-10, default 2), when the
  iPad that turned it on disconnects, or with "remote": false in config.json (then it can't turn on at all).
* Only relative mouse moves, left/right clicks, wheel scrolling and plain text. Text is typed as Unicode
  characters (no key combos, no Enter/Tab/Esc or other control keys), so it can't press shortcuts.
* Every value is a bounded number or a short printable string, and each kind of input has a rate limit.
STATSPAD_FAKE_PC=1 swaps in a backend that only records what it would have done.

Pointer smoothness (v2.7): the iPad sends the raw finger movement of each touchmove (~60 per second, with the
milliseconds it covered). The PC applies speed and acceleration from the smoothed finger velocity, then a glide
thread spreads every message over the time it took on the iPad, as ~250 small steps per second with sub-pixel
remainders kept, behind a 24 ms buffer that rides out Wi-Fi jitter. Before, each ~33 ms batch was one jump.
"""
import collections
import math
import threading
import time

from . import paths

MOVE_MAX = 600        # finger points per message (the page sends each touchmove, ~16 ms of movement)
SPAN_MAX = 250        # ms of finger time one move message may cover
SPEEDS = (60, 80, 100, 130, 170)   # pointer speed presets in % (Settings > Remote)
WHEEL_MAX = 1200      # wheel units per message (120 = one notch)
TEXT_MAX = 200        # characters per message
LIMITS = {            # kind: (burst, per second)
    "move": (90, 70), "click": (6, 8), "scroll": (40, 30), "type": (4, 3), "on": (3, 0.5),
}


class Bucket:
    def __init__(self, burst, rate, clock):
        self.burst, self.rate, self.clock = burst, rate, clock
        self.tokens, self.t = float(burst), clock()

    def take(self):
        now = self.clock()
        self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
        self.t = now
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True


def _num(v, lim, what):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or abs(v) > lim:
        raise ValueError("%s must be a number up to %d" % (what, lim))
    return int(round(v))


def _numf(v, lim, what):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or abs(v) > lim:
        raise ValueError("%s must be a number up to %d" % (what, lim))
    return float(v)


def gain(v, speed=100, accel=True):
    """Pointer pixels per finger point at finger speed v (points per ms): 1.4x when slow (precise), up to
    4.6x for fast flicks; a flat 2.4x without acceleration. speed scales both (100 = default)."""
    g = 1.4 + min(3.2, v * 2.2) if accel else 2.4
    return g * speed / 100.0


class Glide:
    """Turns move messages into a steady stream of small integer steps (pure logic; GlideThread runs it).

    feed(dx, dy, span, now): pixels to move and the seconds the finger took for them.
    step(now): integer (dx, dy) to inject now. Each message plays over its own span, back to back, so the pointer
    keeps the finger's speed. A stroke starts BUFFER late so a late packet doesn't stall it; if more than MAX_LAG
    is queued (a burst after a Wi-Fi hiccup) it plays faster until caught up. Fractions carry to the next step."""
    BUFFER, MAX_LAG, IDLE = 0.024, 0.070, 0.25

    def __init__(self):
        self.q = collections.deque()   # [dx, dy, seconds] still to play
        self.rx = self.ry = 0.0        # sub-pixel remainders
        self.t = None                  # playout clock: time up to which the queue has been played
        self.start = 0.0
        self.fed = -1e9

    def queued(self):
        return sum(seg[2] for seg in self.q)

    def feed(self, dx, dy, span, now):
        span = min(max(span, 0.004), SPAN_MAX / 1000.0)
        if not self.q:
            if now - self.fed > self.IDLE:     # a new stroke: buffer, forget old fractions
                self.start, self.rx, self.ry, self.t = now + self.BUFFER, 0.0, 0.0, None
            elif self.t is None or self.t < now:
                self.t = now                   # mid-stroke gap: carry on right away
        self.fed = now
        self.q.append([dx, dy, span])

    def step(self, now):
        if not self.q or now < self.start:
            return 0, 0
        if self.t is None:
            self.t = self.start
        dt = max(0.0, now - self.t)
        self.t = now
        lag = self.queued()
        if lag > self.MAX_LAG:
            dt *= min(4.0, lag / self.MAX_LAG)
        mx = my = 0.0
        while dt > 1e-9 and self.q:
            seg = self.q[0]
            use = min(dt, seg[2])
            f = use / seg[2]
            px, py = seg[0] * f, seg[1] * f
            mx += px
            my += py
            seg[0] -= px
            seg[1] -= py
            seg[2] -= use
            dt -= use
            if seg[2] <= 1e-9:
                mx += seg[0]
                my += seg[1]
                self.q.popleft()
        self.rx += mx
        self.ry += my
        ix, iy = int(self.rx + math.copysign(1e-6, self.rx)), int(self.ry + math.copysign(1e-6, self.ry))  # toward zero (float drift aside); the rest waits
        self.rx -= ix
        self.ry -= iy
        return ix, iy

    def clear(self):
        self.q.clear()
        self.rx = self.ry = 0.0
        self.t = None


class GlideThread:
    """Runs a Glide at ~300 Hz on its own above-normal-priority thread, so stats, media or NVML work on the
    server loop can't delay the pointer. It sleeps when idle and exits after a few idle seconds."""
    TICK = 0.003

    def __init__(self, backend, clock=time.perf_counter):
        self.b, self.clock, self.g = backend, clock, Glide()
        self.lock, self.wake = threading.Lock(), threading.Event()
        self.input = threading.Lock()     # held around each pointer step: stop() waits for one that is running
        self.epoch = 0                    # bumped by clear() and stop(): a step taken before is dropped
        self.thread, self.error, self.stop_ev = None, None, threading.Event()

    def feed(self, dx, dy, span):
        with self.lock:
            self.g.feed(dx, dy, span, self.clock())
            if not self.thread or not self.thread.is_alive() or self.stop_ev.is_set():
                self.stop_ev = threading.Event()          # a stopped thread ends on its own event; this one is new
                self.thread = threading.Thread(target=self._run, args=(self.stop_ev,), name="remote-glide",
                                               daemon=True)
                self.thread.start()
        self.wake.set()

    def clear(self):
        with self.lock:
            self.g.clear()
            self.epoch += 1

    def stop(self):
        """Remote went off: the queue empties, a step already taken is dropped, a step being sent finishes before
        this returns (so none lands afterwards), and the thread ends now instead of after its idle wait."""
        with self.input:
            with self.lock:
                self.g.clear()
                self.epoch += 1
                self.stop_ev.set()
        self.wake.set()

    def take_error(self):
        e, self.error = self.error, None
        return e

    def _run(self, stop):
        from . import platform
        platform.features().boost_thread()     # this thread only; keeps steps on time when the PC is busy
        idle = 0.0
        while not stop.is_set():
            with self.lock:
                busy = bool(self.g.q)
                ix, iy = self.g.step(self.clock()) if busy else (0, 0)
                epoch = self.epoch
            if ix or iy:
                with self.input:                          # checked again right before each step is sent
                    if stop.is_set() or epoch != self.epoch:
                        continue
                    try:
                        self.b.move(ix, iy)
                    except OSError as e:
                        self.error = e
                        self.clear()
            if busy:
                idle = 0.0
                time.sleep(self.TICK)
            else:
                self.wake.clear()
                if not self.wake.wait(1.0):
                    idle += 1.0
                    if idle >= 5:
                        with self.lock:
                            if not self.g.q:
                                self.thread = None
                                return


def clean_text(t):
    if not isinstance(t, str) or not 1 <= len(t) <= TEXT_MAX:
        raise ValueError("text must be 1-%d characters" % TEXT_MAX)
    if any(ord(c) < 32 or 0x7F <= ord(c) < 0xA0 or 0xD800 <= ord(c) <= 0xDFFF for c in t):
        raise ValueError("only plain text can be typed")
    return t


class Remote:
    def __init__(self, backend, enabled=True, clock=time.monotonic, smooth=True, reason=None):
        self.b, self.enabled, self.clock = backend, enabled, clock
        self.reason = reason  # why there's no backend on this PC (None: there is one, or only config turned it off)
        self.active, self.owner, self.last, self.minutes = False, None, 0.0, 2
        self.speed, self.accel, self.v, self.vt = 100, True, 0.0, -1e9   # pointer settings, smoothed finger speed
        self.glide = GlideThread(backend) if smooth and backend else None
        self.buckets = {k: Bucket(b, r, clock) for k, (b, r) in LIMITS.items()}
        self.ended = None     # why it last turned off: "switch", "timeout", "disconnect", "config"

    def state(self):
        left = max(0, int(self.minutes * 60 - (self.clock() - self.last))) if self.active else 0
        return {"type": "remote", "available": bool(self.enabled and self.b), "active": self.active,
                "minutes": self.minutes, "left": left, "ended": self.ended}

    def turn_on(self, owner, minutes):
        if not self.enabled or not self.b:
            raise ValueError(self.reason or "Remote is off in config.json")
        if not self.buckets["on"].take():
            raise ValueError("Too many tries: wait a moment")
        self.active, self.owner, self.minutes, self.last, self.ended = True, owner, minutes, self.clock(), None

    def turn_off(self, why="switch"):
        was = self.active
        self.active, self.owner = False, None
        if self.glide:
            self.glide.stop()    # off means the pointer stops now, even mid-glide, and the glide thread ends
        if was:
            self.ended = why
        return was

    def expired(self):
        """True (and now off) when no input arrived for the set minutes."""
        if self.active and self.clock() - self.last > self.minutes * 60:
            return self.turn_off("timeout")
        return False

    def _gate(self, kind):
        if self.expired() or not self.active:
            raise PermissionError("Remote is off: turn it on on the Remote page")
        if not self.buckets[kind].take():
            raise OverflowError(kind)
        self.last = self.clock()

    def move(self, dx, dy, ms=None):
        """ms given (current page): dx/dy are raw finger points over ms milliseconds; speed and acceleration are
        applied here. ms missing (a page loaded before v2.7): dx/dy are already-scaled pixels from ~33 ms."""
        dx, dy = _numf(dx, MOVE_MAX, "dx"), _numf(dy, MOVE_MAX, "dy")
        if ms is not None:
            ms = _numf(ms, SPAN_MAX, "ms")
            if ms < 1:
                raise ValueError("ms must be 1-%d" % SPAN_MAX)
        self._gate("move")
        if self.glide:
            err = self.glide.take_error()
            if err:
                raise err
        if ms is None:
            span = 0.033
        else:
            span, now = ms / 1000.0, self.clock()
            v = math.hypot(dx, dy) / ms
            self.v = v if now - self.vt > 0.15 else self.v * 0.5 + v * 0.5   # smoothed over ~3 messages
            self.vt = now
            g = gain(self.v, self.speed, self.accel)
            dx, dy = dx * g, dy * g
        if not (dx or dy):
            return
        if self.glide:
            self.glide.feed(dx, dy, span)
        else:
            self.b.move(int(round(dx)), int(round(dy)))

    def click(self, button, double=False):
        if button not in ("left", "right"):
            raise ValueError("button must be left or right")
        if not isinstance(double, bool):
            raise ValueError("double must be true or false")
        self._gate("click")
        self.b.click(button, 2 if double and button == "left" else 1)

    def scroll(self, dy, dx=0):
        dy, dx = _num(dy, WHEEL_MAX, "dy"), _num(dx, WHEEL_MAX, "dx")
        self._gate("scroll")
        if dy or dx:
            self.b.scroll(dy, dx)

    def type(self, text):
        text = clean_text(text)
        self._gate("type")
        self.b.type(text)


class FakeInput:
    def __init__(self):
        self.log = []

    def move(self, dx, dy):
        self.log.append(("move", dx, dy))

    def click(self, button, n):
        self.log.append(("click", button, n))

    def scroll(self, dy, dx):
        self.log.append(("scroll", dy, dx))

    def type(self, text):
        self.log.append(("type", text))


def make(cfg):
    """The input backend comes from this OS's adapter (statspad.platform). Without one, Remote is unavailable and
    `reason` says why (the setup page shows it, e.g. macOS without Accessibility permission)."""
    enabled = cfg.get("remote", True) is not False
    if paths.env("FAKE_PC") == "1":
        return Remote(FakeInput(), enabled)
    from . import platform
    backend, reason = platform.features().input_backend()
    if backend is None:
        return Remote(None, False, reason=reason)
    return Remote(backend, enabled)
