# SPDX-License-Identifier: AGPL-3.0-or-later
"""Macros: the buttons a screen can press. One macro is a list of steps (keys, launch an app, open a web address, type
text, media, volume, wait, lock) and a platform ("win", "mac" or "any"; an older entry with no field means
"win", except media, volume and Lock, which mean "any": they run on both, and 0.9.0 wrote them with no field on Macs).

Rules this file keeps (docs/security.md, the P4 review):
- A screen only ever sends an id. Everything below is compiled from config.json at start (server.load_actions);
  nothing a screen sends reaches a step.
- Limits: 10 steps, 500 characters of text, a wait of 0-5000 ms, 10 s of waiting in all.
- A web address is parsed and written back from its parts: http or https only, a host, no spaces or control
  characters, never starting with "-". It goes to the OS as one argument (macOS `open -- url`, Windows
  os.startfile), never through a shell.
- An app step holds the name the picker showed. The program is looked up on this PC when the macro runs
  (platform.apps()), so a config.json can't point a screen's button at a path.
- Text typed by a step is never printed, logged or sent to a screen.
- One macro runs at a time (a second press is refused, not queued) and one screen can press only so often.
- Entries without "steps" (type media, volume, hotkey, launch with path and args, lock) are read as one step and keep
  running as before. The editor writes untouched ones back unchanged; launch entries (path and args) stay read-only,
  the others become steps when the owner saves them.
"""
import re
import sys
import threading
import time
from collections import deque
from urllib.parse import urlsplit, urlunsplit

from . import platform

PLATFORMS = ("win", "mac", "any")
STEP_TYPES = ("keys", "launch", "url", "text", "media", "volume", "wait", "lock")
MAX_STEPS = 10
MAX_TEXT = 500
MAX_WAIT_MS = 5000
MAX_WAIT_TOTAL_MS = 10000
MAX_URL = 2000
MAX_KEYS = 60
RISKY = ("keys", "launch", "url", "text")     # a macro with one of these is never offered to Statsy by default
LEGACY_TYPES = ("media", "volume", "hotkey", "launch", "lock")
APP_NAME = re.compile(r"[^\x00-\x1f\x7f/\\]{1,80}")


def here():
    """This host as a macro's "platform" value: win, mac, or linux (which only runs "any")."""
    return {"win32": "win", "darwin": "mac"}.get(sys.platform, "linux")


def entry_platform(a):
    """The platform an entry is for. An older entry marked "any" that presses an OS-specific chord (Win+L or another
    Win chord, or a cmd chord) is read as that OS's own entry, so the other OS never shows or runs it. The file is
    not changed until the owner saves. An older entry with no "platform" field that is media, volume or Lock (made by
    0.9.0 on a Mac as well as on Windows) is for any OS: those run on both, so an updated Mac keeps its buttons."""
    if "platform" not in a and is_legacy(a) and a.get("type") in ("media", "volume", "lock"):
        return "any"
    p = a.get("platform", "win")
    if p not in PLATFORMS:
        raise ValueError("platform must be win, mac or any")
    if p == "any" and is_legacy(a) and a.get("type") == "hotkey":
        parts = [x.strip() for x in str(a.get("keys", "")).lower().split("+")]
        if "cmd" in parts or "command" in parts:
            return "mac"
        if "win" in parts:
            return "win"
    return p


def runs_here(a, host=None):
    return entry_platform(a) in (host or here(), "any")


def is_legacy(a):
    return "steps" not in a


def clean_url(u):
    """The address as http or https, written back from its parts. ValueError for anything else."""
    if not isinstance(u, str) or not u.strip() or len(u) > MAX_URL:
        raise ValueError("url must be a web address")
    u = u.strip()
    if u.startswith("-") or re.search(r"[\x00-\x20\x7f\\]", u):
        raise ValueError("that isn't a web address")
    try:
        p = urlsplit(u)
        host = p.hostname
        port = p.port
    except ValueError:
        raise ValueError("that isn't a web address")
    if p.scheme.lower() not in ("http", "https") or not host or p.username is not None or p.password is not None:
        raise ValueError("only http and https web addresses work")
    netloc = ("[%s]" % host if ":" in host else host) + (":%d" % port if port else "")
    out = urlunsplit((p.scheme.lower(), netloc, p.path, p.query, p.fragment))
    if out.startswith("-") or len(out) > MAX_URL:
        raise ValueError("that isn't a web address")
    return out


def clean_step(s, ops):
    """One step as a plain dict with only its own fields. ValueError says what is wrong."""
    if not isinstance(s, dict):
        raise ValueError("a step must be an object")
    t = s.get("type")
    if t == "keys":
        k = s.get("keys")
        if not isinstance(k, str) or not k.strip() or len(k) > MAX_KEYS:
            raise ValueError("keys must be a combination like ctrl+shift+s")
        ops.parse_combo(k)
        return {"type": "keys", "keys": k.strip()}
    if t == "launch":
        a = s.get("app")
        if not isinstance(a, str) or not APP_NAME.fullmatch(a) or a.startswith("-"):
            raise ValueError("app must be an app's name from the list")
        return {"type": "launch", "app": a}
    if t == "url":
        return {"type": "url", "url": clean_url(s.get("url"))}
    if t == "text":
        x = s.get("text")
        if not isinstance(x, str) or not x or len(x) > MAX_TEXT or "\x00" in x:
            raise ValueError("text must be 1-%d characters" % MAX_TEXT)
        return {"type": "text", "text": x}
    if t in ("media", "volume"):
        table = ops.MEDIA if t == "media" else ops.VOLUME
        if s.get("key") not in table:
            raise ValueError("unknown %s key" % t)
        return {"type": t, "key": s["key"]}
    if t == "wait":
        ms = s.get("ms")
        if isinstance(ms, bool) or not isinstance(ms, int) or not 0 <= ms <= MAX_WAIT_MS:
            raise ValueError("wait must be 0-%d ms" % MAX_WAIT_MS)
        return {"type": "wait", "ms": ms}
    if t == "lock":
        return {"type": "lock"}
    raise ValueError("bad step type %r" % (t if isinstance(t, str) else None))


def clean_steps(steps, ops):
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise ValueError("a macro needs 1-%d steps" % MAX_STEPS)
    out = [clean_step(s, ops) for s in steps]
    if sum(s["ms"] for s in out if s["type"] == "wait") > MAX_WAIT_TOTAL_MS:
        raise ValueError("waits add up to at most %d s" % (MAX_WAIT_TOTAL_MS // 1000))
    return out


def legacy_steps(a):
    """What an older entry does, as steps (for the editor's read-only view; the entry itself stays as it is)."""
    t = a.get("type")
    if t == "lock" or (t == "hotkey" and str(a.get("keys", "")).replace(" ", "").lower() == "win+l"):
        return [{"type": "lock"}]
    if t == "hotkey":
        return [{"type": "keys", "keys": str(a.get("keys", ""))}]
    if t in ("media", "volume"):
        return [{"type": t, "key": a.get("key")}]
    if t == "launch":
        return [{"type": "launch", "app": str(a.get("path", ""))}]
    return []


def risky(a):
    """True when the macro types, opens, or sends keys (Shield: such a macro is off for Statsy until the owner ticks it)."""
    steps = a["steps"] if not is_legacy(a) and isinstance(a.get("steps"), list) else legacy_steps(a)
    return any(isinstance(s, dict) and s.get("type") in RISKY for s in steps)


# ---------- running ----------
def resolve_app(name):
    """The program of an app the picker listed, looked up on this PC now. KeyError when it isn't installed."""
    found = platform.features().apps()
    if name not in found:
        raise KeyError("app not found")
    return found[name]


def run_step(s, ops):
    t = s["type"]
    if t == "keys":
        if s["keys"].replace(" ", "").lower() == "win+l":
            ops.lock()                                  # injected Win+L is ignored by Windows
        else:
            ops.press(ops.parse_combo(s["keys"]))
    elif t == "lock":
        ops.lock()
    elif t in ("media", "volume"):
        ops.press([(ops.MEDIA if t == "media" else ops.VOLUME)[s["key"]]])
    elif t == "wait":
        time.sleep(s["ms"] / 1000.0)
    elif t == "launch":
        platform.features().open_app(resolve_app(s["app"]))
    elif t == "url":
        platform.features().open_url(clean_url(s["url"]))
    elif t == "text":
        backend, why = platform.features().input_backend()
        if backend is None:
            raise OSError(why or "typing isn't available")
        backend.type(s["text"])


class Stopped(Exception):
    """A run that stopped on purpose, with a short `reason` the screen can show: REASON_BUDGET (too long or too many
    steps), REASON_OS (a Win key on a Mac, in a macro for any OS) or REASON_ACCESS (macOS Accessibility is off)."""

    def __init__(self, reason, step=None):
        Exception.__init__(self, reason)
        self.reason, self.step = reason, step


REASON_BUDGET, REASON_OS, REASON_ACCESS = "budget", "not for this OS", "accessibility"
WIN_VK = 0x5B                                   # the Win key's code (parse_combo): macOS would read it as Command


def reason_of(e):
    """The short reason of a stopped or refused run, else None. macOS words its Accessibility error with that name."""
    if isinstance(e, Stopped):
        return e.reason
    return REASON_ACCESS if "Accessibility" in str(e) else None


def win_chord_off_os(vks, plat):
    """A Win chord in a macro for "any" OS isn't run on a Mac (the editor says so): no Ctrl-to-Cmd guessing."""
    return plat == "any" and here() == "mac" and WIN_VK in vks


def make_run(steps, ops, plat=None):
    """The macro as one function. The budget (10 steps, 500 characters in a text step, 10 s in all) is kept here as well
    as when the steps are cleaned. The 10 s count each step's own run time: a wait sleeps at most the time left, a
    step that waits on a program gets the time left as its timeout (platform.time_left), and once the time is used up
    no further step starts. A run past 10 s is never a success: it stops with reason "budget"."""
    limit = MAX_WAIT_TOTAL_MS / 1000.0

    def run():
        if len(steps) > MAX_STEPS:
            raise Stopped(REASON_BUDGET, 0)
        start, skipped = time.monotonic(), None

        def left():
            return limit - (time.monotonic() - start)
        platform.BUDGET.left = left
        i = 0
        try:
            for i, s in enumerate(steps):
                t = s["type"]
                if left() <= 0 or (t == "text" and len(s["text"]) > MAX_TEXT):
                    raise Stopped(REASON_BUDGET, i)
                if t == "keys" and plat == "any" and win_chord_off_os(ops.parse_combo(s["keys"]), plat):
                    skipped = i if skipped is None else skipped
                    continue
                if t == "wait":
                    want = s["ms"] / 1000.0
                    cut = min(want, left())                 # sleeps at most the time left
                    time.sleep(cut)
                    if cut < want:
                        raise Stopped(REASON_BUDGET, i)
                else:
                    run_step(s, ops)
                    if left() < 0:                          # the step itself took it past 10 s
                        raise Stopped(REASON_BUDGET, i)
        except Stopped:
            raise
        except Exception as e:
            if isinstance(e, platform.BudgetSpent) or left() <= 0:                                 # a program that timed out on the time left
                raise Stopped(REASON_BUDGET, i)
            e.step = i                                  # which step stopped it (the editor's Test shows it)
            raise
        finally:
            platform.BUDGET.left = None
        if skipped is not None:
            raise Stopped(REASON_OS, skipped)
    return run


class Gate:
    """One macro at a time (a second press is refused, not queued) and at most `per` presses from one screen in
    `span` seconds."""

    def __init__(self, per=20, span=10.0, clock=time.monotonic):
        self.per, self.span, self.clock = per, span, clock
        self.lock = threading.Lock()
        self.seen = {}

    def _rate(self, who):
        now = self.clock()
        q = self.seen.setdefault(who, deque())
        while q and now - q[0] > self.span:
            q.popleft()
        if len(q) >= self.per:
            return False
        q.append(now)
        if len(self.seen) > 64:
            for k in [k for k, v in self.seen.items() if not v or now - v[-1] > self.span]:
                del self.seen[k]
        return True

    def run(self, who, fn):
        """(True, None), or (False, why): too fast, busy, or the macro raised (the reason is only printed by the caller)."""
        if not self._rate(who):
            return False, "too many presses"
        if not self.lock.acquire(blocking=False):
            return False, "another button is still running"
        try:
            fn()
        finally:
            self.lock.release()
        return True, None


GATE = Gate()
