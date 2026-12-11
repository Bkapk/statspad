# SPDX-License-Identifier: AGPL-3.0-or-later
"""The operating-system seam, one module per platform with the same functions (docs/platforms.md has the table).

current(): what the launcher needs (one-copy lock, background processes, port owner, the sign-in task). Windows
only: on other systems `statspad run` runs in the foreground.

features(): what the server needs, the same names on every platform:
  NAME, KEYCHAIN                      shown in messages ("Windows Credential Manager", "macOS Keychain")
  OWN_KEYS_IN_FILE                    True: the PC's own random keys live in the private .secrets.json, not the
                                      keychain (macOS asks for the login password again after every update of an
                                      ad-hoc signed app)
  audio_backend()                     volume and mute (pc.Audio wraps it with the rules); raises when unavailable
  windows_backend(), clipboard_backend()   open windows and the clipboard; None where there are none
  input_backend()                     (backend, None) for the Remote trackpad, or (None, the reason it can't run)
  media_backend()                     Now Playing (an object with async read() and async command(op, pos)), or None
  gpu_sources()                       which GPU readers to try ("nvml", "lhm"); () for none
  press(vks), lock()                  macro keys and Lock PC
  launch(cmd, cwd)                    a launch button: the program and its arguments, never through a shell
  autostart()                         an object with get() and set(on), both returning an Op: start with the PC
Each server module (pc, media, remote, server, onboard) asks features() instead of the OS directly.

The demo (`statspad demo`) seals this seam: between enter_demo() and leave_demo(), features() returns the demo's
adapter (platform/demo.py) whatever platform is asked for, and current() refuses, so no rebuilt button or backend
can reach windows.py or macos.py.

Every autostart and background-task operation (query, create, delete, run, end, load, unload, list) returns an Op:
ok, absent (verified not there) or failed (with the reason). See Op.
"""
import os
import sys
import threading


class Unsupported(RuntimeError):
    """This OS has no adapter yet."""


class _Budget(threading.local):
    left = None


BUDGET = _Budget()          # set by macros.make_run while a macro runs: left() = seconds of its 10 s budget that remain


def time_left():
    """Seconds a macro step may still take (None: no macro is running). An adapter that waits on a program, such as
    macOS osascript, uses it as that program's timeout."""
    f = BUDGET.left
    return f() if f else None


class BudgetSpent(Exception):
    """The macro's 10 s are used up: no new adapter work starts. Deliberately not an OSError, so an adapter's own
    "that failed, try something else" handling can't swallow it; the macro runner turns it into the reason "budget"."""


def bounded(timeout):
    """The timeout for one program an adapter starts: `timeout`, or the time a running macro has left if that is
    shorter. Raises BudgetSpent, before anything is started, once there is no time left."""
    left = time_left()
    if left is None:
        return timeout
    if left <= 0:
        raise BudgetSpent("the macro's time is used up")
    return min(timeout, left)


class Op:
    """The outcome of one autostart or task operation, one of three:
    - ok: done, or the thing is there (detail: e.g. the task's state)
    - absent: verified not there, by the OS's own answer that it doesn't exist
    - failed: anything else, with the reason. A timeout, a denial, output that can't be parsed and an unexpected exit
      code are failed, never absent.
    Only ok and absent may lead to deleting a file or reporting success. An Op is deliberately not a truth value
    (`if op:` raises TypeError): every caller says which of the three it handles."""
    OK, ABSENT, FAILED = "ok", "absent", "failed"

    def __init__(self, state, reason="", detail=None):
        if state not in (self.OK, self.ABSENT, self.FAILED):
            raise ValueError(state)
        self.state, self.reason, self.detail = state, reason or "", detail

    is_ok = property(lambda self: self.state == self.OK)
    is_absent = property(lambda self: self.state == self.ABSENT)
    is_failed = property(lambda self: self.state == self.FAILED)
    done = property(lambda self: self.state != self.FAILED)          # ok or absent: the caller may go on

    def __bool__(self):
        raise TypeError("an Op is ok, absent or failed: check .is_ok, .is_absent, .is_failed or .done")

    def __repr__(self):
        return "Op(%s%s)" % (self.state, ", %r" % self.reason if self.reason else "")


def ok(detail=None, reason=""):
    return Op(Op.OK, reason, detail)


def absent(reason=""):
    return Op(Op.ABSENT, reason)


def failed(reason):
    return Op(Op.FAILED, reason or "failed for an unknown reason")


_demo = None        # the demo's adapter while `statspad demo` runs (enter_demo), else None


def enter_demo():
    global _demo
    from . import demo
    _demo = demo


def leave_demo():
    global _demo
    _demo = None


def in_demo():
    return _demo is not None


def current():
    """The launcher adapter for this OS."""
    if _demo is not None:
        raise Unsupported("the demo has no background start, stop or autostart")
    if os.name == "nt":
        from . import windows
        return windows
    raise Unsupported("background start, stop and autostart work on Windows only for now; use `statspad run`")


def features(platform=None):
    """The feature adapter for platform (a sys.platform value; default: this OS). In the demo: the demo's, always."""
    if _demo is not None:
        return _demo
    p = platform or sys.platform
    if p == "win32":
        from . import windows
        return windows
    if p == "darwin":
        from . import macos
        return macos
    from . import other
    return other
