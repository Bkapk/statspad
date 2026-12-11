# SPDX-License-Identifier: AGPL-3.0-or-later
"""The installed app's tray app (desktop/, Tauri): the server's side of the link to it.

In the installed app the tray app ("statspad-app") starts this server (`statspad run`) and passes two things in the
environment, never on disk: STATSPAD_SHELL_URL (http://127.0.0.1:<port>, a listener only the tray app has) and
STATSPAD_SHELL_TOKEN (a random 64-hex token, sent back in X-Statspad-Shell). The server moves both out of its
environment at startup (take()), so the programs it starts never inherit them. Through it:

    POST /hello            the server is listening: its port, PID and LAN address (the tray's "running at" status
                           and tooltip, and when it opens a page), and this run's owner token, with which the tray's
                           window opens the PC's app page (statspad/app_window.py)
    GET  /update/state     what the tray's updater already knows: its switch, a verified update waiting, the last
                           check (no network; statspad/updates.py shows it)
    GET  /update/check     a person's Check now: is a newer Statspad out? The tray's Tauri updater answers
    POST /update/install   a person's one-click update: the tray asks the feed again, downloads and verifies, then
                           stops this server and installs

Also: the tray stops the server by closing its stdin (a clean aiohttp shutdown), so this server watches for that;
"Start at sign-in" is the tray app's entry (`statspad-app --autostart on|off|status`), and the CLI's start, stop
and open hand over to the tray app (statspad/cli.py). A copy run from source has none of this: active() is False.
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__, paths

HEADER = "X-Statspad-Shell"
TIMEOUT = 10
APP_NAMES = ("statspad-app.exe", "statspad-app")
TEST_APP_NAMES = ("statspad-dev-app.exe", "statspad-dev-app")   # packaging/dev-identity.json mainBinaryName


class ShellError(Exception):
    """The tray app said no, or didn't answer. kind: "offline" (no network), "rejected" (a check failed),
    "current" (nothing newer), "busy", "unreachable" (the tray app itself didn't answer)."""
    def __init__(self, msg, kind="unreachable"):
        super().__init__(msg)
        self.kind = kind


_LINK = None                     # (address, token) once take() moved them out of the environment


def take():
    """server.main(), before anything else: move the link's address and token out of os.environ into this module.
    Programs the server starts (launch buttons, the AI CLIs, `statspad` commands) then don't inherit the token."""
    global _LINK
    _LINK = (os.environ.pop("STATSPAD_SHELL_URL", "") or "", os.environ.pop("STATSPAD_SHELL_TOKEN", "") or "")


def _link(i, key):
    return _LINK[i] if _LINK is not None else os.environ.get(key) or ""


def url():
    """The tray app's loopback address, or None. Only http://127.0.0.1:<port>: anything else is ignored."""
    raw = _link(0, "STATSPAD_SHELL_URL")
    try:
        u = urllib.parse.urlsplit(raw)
        port = u.port
    except ValueError:
        return None
    if u.scheme != "http" or u.hostname != "127.0.0.1" or not port or u.path not in ("", "/") \
            or u.username or u.password or u.query or u.fragment:
        return None
    return "http://127.0.0.1:%d" % port


def token():
    t = _link(1, "STATSPAD_SHELL_TOKEN")
    return t if len(t) == 64 and all(c in "0123456789abcdef" for c in t) else None


def active():
    """True when the tray app started this server (both its address and token are set and well-formed)."""
    return bool(url() and token())


def call(method, path, body=None, timeout=TIMEOUT):
    """One request to the tray app: its JSON answer, or ShellError."""
    if not active():
        raise ShellError("Statspad's tray app didn't start this server")
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url() + path, data=data, method=method,
                                 headers={HEADER: token(), "Content-Type": "application/json"})
    # never through a proxy: the address is this PC's loopback
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            raw = r.read(1 << 16)
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read(1 << 16).decode("utf-8"))
        except ValueError:
            d = {}
        d = d if isinstance(d, dict) else {}
        raise ShellError(str(d.get("error") or "the tray app answered HTTP %d" % e.code)[:300],
                         str(d.get("kind") or "rejected"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ShellError("the tray app didn't answer (%s)" % (getattr(e, "reason", None) or type(e).__name__))
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        raise ShellError("the tray app's answer isn't JSON", "rejected")


# ---------- the server's side ----------
def hello(port, wait=30.0, owner=None):
    """Wait until this server answers on its port, then tell the tray app (its readiness signal). Runs on a thread
    after startup. True once the tray app acknowledged. owner: this run's owner token for the app window
    (statspad/app_window.py); it goes only to the tray app, over this authenticated loopback link."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/hello" % port, timeout=2):
                break
        except urllib.error.HTTPError:
            break                                       # it answers: that's enough
        except (urllib.error.URLError, OSError):
            time.sleep(0.25)
    from .access import lan_ipv4
    ips = lan_ipv4()
    body = {"port": port, "pid": os.getpid(), "version": __version__}
    if ips:
        body["address"] = ips[0]                        # the tray shows "running at <address>:<port>"
    if owner:
        body["owner"] = owner                           # the tray's window opens /app#owner=<token>; call() sends
                                                        # only to the tray app's own link, with its token
    for _ in range(3):
        try:
            call("POST", "/hello", body)
            return True
        except ShellError as e:
            print("tray app: %s" % e)
            time.sleep(1)
    return False


def watch_stdin(stop, stream=None):
    """Call stop() when stdin closes: the tray app's "stop now" (Quit, Stop server, sign-out, an update). Runs on a
    daemon thread."""
    stream = stream if stream is not None else sys.stdin
    try:
        while True:
            chunk = stream.buffer.read(1) if hasattr(stream, "buffer") else stream.read(1)
            if not chunk:
                break
    except (OSError, ValueError):
        pass
    stop()


def attach(app, port):
    """server.main(): under the tray app, add the hello and the stdin watcher to the app's startup."""
    if not active():
        return

    async def on_startup(_app):
        import asyncio
        from aiohttp import web
        loop = asyncio.get_running_loop()

        def graceful():
            def raise_exit():
                raise web.GracefulExit()
            loop.call_soon_threadsafe(raise_exit)         # first: a dead stdout pipe must not stop the exit
            try:
                print("tray app: stopping")
            except OSError:
                pass
        threading.Thread(target=watch_stdin, args=(graceful,), daemon=True, name="shell-stdin").start()
        threading.Thread(target=hello, args=(port, 30.0, app.get("owner_token")), daemon=True,
                         name="shell-hello").start()

    app.on_startup.append(on_startup)


# ---------- the tray app's program, for the CLI and setup ----------
def app_path():
    """The tray app in this installed app, or None (from source, or a bare PyInstaller build).
    Windows: <install>\\statspad-app.exe next to server\\; macOS: Statspad.app/Contents/MacOS/statspad-app (the
    server sits in Contents/Resources/server/)."""
    if not paths.frozen():
        return None
    here = Path(sys.executable).resolve().parent             # .../server
    for p in [here.parent / n for n in APP_NAMES] + [here.parent.parent / "MacOS" / "statspad-app"]:
        if p.is_file():
            return p
    return None


def installed():
    """True in the installed app with its tray app (the only copy that installs updates)."""
    return app_path() is not None


def run_app(args, wait=True, timeout=30):
    """Run the tray app with args. wait: its exit code (2 when it couldn't run); else start it detached, 0."""
    exe = app_path()
    if exe is None:
        return 2
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
          "cwd": str(exe.parent)}
    if os.name == "nt":
        kw["creationflags"] = 0x08000000 | (0 if wait else 0x00000200 | 0x00000008)  # NO_WINDOW, NEW_GROUP|DETACHED
    else:
        kw["start_new_session"] = not wait
    try:
        if not wait:
            subprocess.Popen([str(exe)] + list(args), **kw)
            return 0
        return subprocess.run([str(exe)] + list(args), timeout=timeout, **kw).returncode
    except (OSError, subprocess.TimeoutExpired):
        return 2


class ShellAutostart:
    """"Start at sign-in" in the installed app: the tray app's own entry (Windows: HKCU Run "Statspad"; macOS: a
    LaunchAgent), which starts the tray app, never the bare server. get() and set(on) return a platform.Op."""

    def __init__(self, run=None):
        self.run = run or run_app

    def get(self):
        from .platform import absent, failed, ok
        code = self.run(["--autostart", "status"])
        return ok() if code == 0 else absent() if code == 1 else failed("the tray app couldn't read its autostart")

    def set(self, on):
        from .platform import failed, ok
        if self.run(["--autostart", "on" if on else "off"]) != 0:
            return failed("the tray app couldn't turn Start at sign-in %s" % ("on" if on else "off"))
        return ok()


class NoAutostart:
    """A local test build ("Statspad Dev") never starts at sign-in, and never touches the real app's entry or the
    from-source Task Scheduler task "Statspad": get() is always absent, set(True) fails, set(False) has nothing to
    do."""

    REASON = "a test build never starts at sign-in"

    def get(self):
        from .platform import absent
        return absent()

    def set(self, on):
        from .platform import absent, failed
        return failed(self.REASON) if on else absent()


def is_test_build():
    """True in a local test build: its tray app says so (STATSPAD_NO_AUTOSTART=1, desktop/src-tauri/src/main.rs
    test_identity_env), or, for a `statspad` command run from a terminal without that variable, the test build's tray
    program sits next to this server."""
    if os.environ.get("STATSPAD_NO_AUTOSTART") == "1":
        return True
    if not paths.frozen():
        return False
    here = Path(sys.executable).resolve().parent
    return any((d / n).is_file() for d in (here.parent, here.parent.parent / "MacOS") for n in TEST_APP_NAMES)


def autostart():
    """NoAutostart in a test build; ShellAutostart in the installed app; else None (the caller uses the from-source
    mechanism)."""
    if is_test_build():
        return NoAutostart()
    return ShellAutostart() if installed() else None
