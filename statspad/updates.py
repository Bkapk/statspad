# SPDX-License-Identifier: AGPL-3.0-or-later
"""Updates: what the installed app's tray updater knows, shown here, and the person's one-click install relayed to it
(docs/install.md, "Updates").

One updater: the installed app's tray app (desktop/, the Tauri updater). It alone decides when to check (shortly
after it starts and every 6 hours, unless the person turned that off in the tray) and it alone downloads, verifies
and installs. This server never checks on a schedule, never downloads, and never installs by itself. It:
  - reads the tray's update state over their loopback link (GET /update/state: no network) and shows it: the
    "Update available" banner on the screens, the Updates card in setup, the Health row;
  - relays what a person asks for: "Check now" (GET /update/check), the one-click install (POST /update/install)
    and the on/off switch of the tray's automatic check (POST /update/auto; the caller decides who may).
    Before any install starts, the tray asks the release feed again and installs only the version still offered.

Errors shown on screens are short fixed texts by kind (ERRORS); the tray's own message, which can name local paths,
stays in the tray's log on the PC.

A copy run from source (`uv run statspad`) has no tray app: it updates with git and uv, and never asks anything.
"""
import asyncio
import re
import time

from . import __version__, shell

REPO = "Bkapk/statspad"
POLL_EVERY = 60                           # s between reads of the tray's state (loopback only, no network)
INSTALL_WAIT = 2 * 3600 + 10 * 60         # s the tray app may take to confirm, download (its total timeout: 2 h) and verify
RELEASE = re.compile(r"^(\d{1,4})\.(\d{1,4})\.(\d{1,4})$")
# A dev build: 0.9.0.dev0 in the source tree (PEP 440), 0.9.0-dev.3 in a dev installer (semver, as the tray app and
# the file name have it: packaging/build.ps1 -Dev). Both sort before the release 0.9.0.
VERSION = re.compile(r"^(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:\.dev(\d{1,6})|-dev\.(\d{1,6}))?$")
FROM_SOURCE = "This copy runs from source: update it with `git pull` and `uv sync` (docs/install.md)."
# What a screen may show for each kind of failure. Never the raw message (it can carry local paths).
# "none" (no release is published yet, GitHub answers 404) and "offline" (no network, a timeout, GitHub down) are not
# errors: a screen shows them as a calm note (CALM), never as "the check failed".
ERRORS = {
    "none": "No update found right now. Statspad checks again later.",
    "offline": "Couldn't reach GitHub, will try again later.",
    "rejected": "The update didn't pass its safety checks, so nothing was installed.",
    "unavailable": "The Statspad tray app isn't answering. Restart Statspad from the Start menu.",
    "busy": "An update is already running.",
    "current": "Statspad is already the newest.",
    "not_saved": "The tray app couldn't save the choice.",
    "from_source": FROM_SOURCE,
}


CALM = ("none", "offline")


class UpdateError(Exception):
    kind = "rejected"

    def text(self):
        """What a screen shows: a fixed text for the kind."""
        return ERRORS.get(self.kind, ERRORS["rejected"])


class Rejected(UpdateError):
    """The release or the tray's answer didn't pass a check (signature, version)."""


class Offline(UpdateError):
    """No answer from the release feed (no network, a timeout, GitHub down)."""
    kind = "offline"


class NoRelease(UpdateError):
    """The release feed has no release yet (GitHub answers 404): nothing newer, which is not an error."""
    kind = "none"


class Unavailable(Offline):
    """The tray app itself didn't answer on the loopback link (it may be restarting)."""
    kind = "unavailable"


class FromSource(UpdateError):
    """No tray app: a copy run from source never asks (FROM_SOURCE)."""
    kind = "from_source"


class Refused(UpdateError, RuntimeError):
    """The tray said no for a plain reason: "current" (nothing newer) or "busy"."""

    def __init__(self, msg, kind):
        super().__init__(msg)
        self.kind = kind


# ---------- versions ----------
def version_key(v):
    """0.9.0-dev.2 < 0.9.0-dev.3 < 0.9.0 < 0.9.1-dev.1 < 0.9.1 (0.9.0.dev3 counts as 0.9.0-dev.3). None for
    anything else."""
    m = VERSION.match(v or "") if isinstance(v, str) else None
    if not m:
        return None
    x, y, z, pep_dev, semver_dev = m.groups()
    dev = pep_dev if pep_dev is not None else semver_dev
    return (int(x), int(y), int(z), 0 if dev is not None else 1, int(dev or 0))


def newer_release(v):
    """v when it is a release (X.Y.Z) newer than this copy, else None. What a screen may offer."""
    return v if isinstance(v, str) and RELEASE.match(v) and version_key(v) > version_key(__version__) else None


def installed():
    """True when the tray app started this server: the only copy whose updates the tray handles."""
    return shell.active()


def notes_url(version):
    return "https://github.com/%s/releases/tag/v%s" % (REPO, version)


def _relay(e):
    """A shell.ShellError as one of ours."""
    if e.kind == "unreachable":
        return Unavailable(str(e))
    if e.kind == "offline":
        return Offline(str(e))
    if e.kind == "none":
        return NoRelease(str(e))
    if e.kind == "current":
        return Refused("Statspad %s is already the newest." % __version__, "current")
    if e.kind == "busy":
        return Refused("An update is already running.", "busy")
    if e.kind == "not_saved":
        return Refused("The tray app couldn't save the choice.", "not_saved")
    return Rejected(str(e))


def _ask(method, path, body=None, timeout=shell.TIMEOUT):
    if not installed():
        raise FromSource(FROM_SOURCE)
    try:
        return shell.call(method, path, body, timeout=timeout)
    except shell.ShellError as e:
        raise _relay(e)


def state():
    """The tray's update state (GET /update/state: what it already knows; it asks nobody). Every field is checked;
    anything odd counts as absent. Raises FromSource / Unavailable / Rejected."""
    r = _ask("GET", "/update/state", timeout=5)
    if not isinstance(r, dict):
        raise Rejected("the tray app's state isn't an object")
    last = r.get("last_check")
    seq = r.get("seq")
    session = r.get("session")
    err = r.get("last_error")
    kind = err.get("kind") if isinstance(err, dict) else None
    return {
        "auto": r.get("auto") if isinstance(r.get("auto"), bool) else None,
        "automatic": r.get("automatic") is True,
        "ready": newer_release(r.get("ready")),
        "last_check": last if isinstance(last, int) and not isinstance(last, bool) and last > 0 else None,
        "session": session if isinstance(session, int) and not isinstance(session, bool) and session >= 0 else None,
        "seq": seq if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0 else None,
        "error_kind": (kind if kind in ERRORS else "rejected") if err is not None else None,
    }


def check():
    """A person's "Check now", asked of the tray's updater. {"version", "notes", "newer"}; raises UpdateError."""
    r = _ask("GET", "/update/check", timeout=90)
    v = r.get("version") if isinstance(r, dict) else None
    if not isinstance(v, str) or not VERSION.match(v):
        raise Rejected("the tray app's answer has no version")
    newer = r.get("newer") is True and newer_release(v) is not None
    # "none" and "offline" are answers (200), not failures: nothing newer could be found, and why
    return {"version": v, "notes": notes_url(v), "newer": newer, "state": r.get("state") if r.get("state") in CALM else None}


def install():
    """A person's one-click update: the tray asks the feed again, downloads and verifies if needed, then stops this
    server and runs the installer. Returns the version being installed; raises UpdateError otherwise."""
    if not installed():
        raise Refused(FROM_SOURCE, "from_source")
    r = _ask("POST", "/update/install", {}, timeout=INSTALL_WAIT)
    v = r.get("version") if isinstance(r, dict) else None
    if not isinstance(v, str) or not RELEASE.match(v):
        raise Rejected("the tray app's answer has no version")
    return v


def set_auto(on):
    """A person's switch for the tray's automatic check (POST /update/auto), relayed: true or false only. Returns
    what the tray now has; raises ValueError for anything but a bool, UpdateError otherwise (FromSource with no
    tray, "not_saved" when the tray couldn't keep it)."""
    if not isinstance(on, bool):
        raise ValueError("auto must be true or false")
    r = _ask("POST", "/update/auto", {"auto": on}, timeout=5)
    got = r.get("auto") if isinstance(r, dict) else None
    if not isinstance(got, bool):
        raise Rejected("the tray app's answer has no switch")
    return got


# ---------- app["updates"]: what the screens, setup and Health show ----------
class Updates:
    """app["updates"]: the last state read from the tray, plus what this server's own relays found. Kept in memory
    only (the tray app is the record). The attributes checked, latest, can_install, error and busy are what the
    views read (and the demo sets)."""

    def __init__(self, data_dir=None):
        self.checked, self.latest, self.can_install, self.error, self.busy = None, None, False, None, None
        self.note, self.note_kind = None, None        # a calm word instead of an error: no release yet, or no network
        self.tray = "ok" if installed() else "none"  # "ok", "unavailable" (no answer), "none" (from source)
        self.state = {}
        self._found, self._found_at = None, 0         # what the last "Check now" found, and when
        self._failed, self._failed_at = None, 0       # this server's last relay failure (an UpdateError), and when
        self._failed_seq, self._seq = 0, 0            # the tray's record number it had seen then, and the latest seen
        self._session = None                          # the tray run the numbers belong to (they restart with the tray)

    def take_state(self, st):
        """A fresh state from the tray. A later check of the tray's knows better than what this server's own relay
        found or failed at earlier: a later success (or one in the same second; the clock counts whole seconds)
        clears an older failure, so Overview shows no stale error. The answer itself ends an "isn't answering"
        failure, even from a tray that restarted and hasn't checked yet (its state is in memory only). The tray's
        newer (or same-second) state wins whatever its kind: a stale calm failure never hides a real error."""
        seq, session = st.get("seq"), st.get("session")
        fresh = session is not None and session != self._session       # a tray run not seen before (a restart)
        if seq is not None and session is not None and not fresh and seq < self._seq:
            # a late answer of an overlapping refresh: the state already applied is newer, keep it
            self.tray = "ok"
            if isinstance(self._failed, Unavailable):
                self._failed, self._failed_at = None, 0
            self._update()
            return
        self.tray, self.state = "ok", st
        last = st.get("last_check") or 0
        if self._found_at and last > self._found_at:
            self._found, self._found_at = None, 0
        # the tray numbers every record it makes (a check, a failed download or verification): any record made since
        # this failure supersedes it, however close in time. Without numbers (an older tray), whole seconds decide.
        newer = (fresh or seq != self._failed_seq) if seq is not None else last >= self._failed_at
        if session is not None:
            self._session = session
        if seq is not None:
            self._seq = seq
        if isinstance(self._failed, Unavailable) or (self._failed is not None and newer):
            self._failed, self._failed_at = None, 0
        self._update()

    def tray_gone(self, e):
        self.tray = "none" if isinstance(e, FromSource) else "unavailable"
        self._update()

    def _update(self):
        st = self.state if self.tray == "ok" else {}
        self.latest = st.get("ready") or self._found
        self.can_install = bool(self.latest and self.tray == "ok")
        self.checked = st.get("last_check") or self.checked
        self.error = self.note = self.note_kind = None
        if self.tray == "unavailable":
            self.error = ERRORS["unavailable"]
            return
        tray_kind = st.get("error_kind")
        failed = self._failed
        if failed is not None and failed.kind in CALM and tray_kind and tray_kind not in CALM:
            failed = None   # an older calm answer never overrides the tray's real error
        kind = failed.kind if failed is not None else tray_kind
        if kind in CALM:
            if not self.latest:   # an update that is ready says more than "no newer release"
                self.note, self.note_kind = ERRORS[kind], kind
        elif failed is not None:
            self.error = failed.text()
        elif kind:
            self.error = ERRORS.get(kind)

    def note_found(self, r, now):
        self._found, self._found_at = (r["version"] if r["newer"] else None), now
        self._failed = None
        self.checked = now
        self._update()

    def note_fail(self, e, now=None):
        self._failed, self._failed_at = e, int(time.time()) if now is None else now   # whole seconds, as the tray's
        self._failed_seq = self._seq
        if e.kind in CALM:
            self.checked = self._failed_at
        if isinstance(e, Unavailable):
            self.tray = "unavailable"
        self._update()

    def view(self):
        st = self.state if self.tray == "ok" else {}
        return {"type": "update", "current": __version__, "available": self.latest,
                "notes": notes_url(self.latest) if self.latest else None, "can_install": self.can_install,
                "installed": installed(), "tray": self.tray, "auto": st.get("auto"),
                "automatic": st.get("automatic", False), "ready": st.get("ready"),
                "checked": self.checked or None, "error": self.error, "note": self.note, "note_kind": self.note_kind,
                "busy": self.busy}


async def refresh(app):
    """Read the tray's state (loopback only) and show it. Owned by the module: if it went off meanwhile, nothing is
    shown (Stale)."""
    from .modules import owned
    u = app["updates"]
    try:
        st = await owned(app, "updates", asyncio.get_running_loop().run_in_executor(None, state))
        u.take_state(st)
    except UpdateError as e:
        u.tray_gone(e)
    await publish_view(app)


async def run_check(app):
    """A person's "Check now" on a worker thread, published to the screens. The result, or None (failed, from source,
    or already busy). From source nothing is asked: the card says how to update instead."""
    from .modules import owned
    u = app["updates"]
    if u.busy:
        return None
    if not installed():
        u.error = FROM_SOURCE
        await publish_view(app)
        return None
    u.busy = "checking"
    await publish_view(app)
    try:
        r = await owned(app, "updates", asyncio.get_running_loop().run_in_executor(None, check))
        if r.get("state"):
            u.note_fail(NoRelease("no release yet") if r["state"] == "none" else Offline("offline"), int(time.time()))
        else:
            u.note_found(r, time.time())
    except UpdateError as e:
        print("update check: %s" % e)
        u.note_fail(e)
        r = None
    finally:
        u.busy = None
    await refresh(app)
    return r


async def run_set_auto(app, on):
    """A person's switch (the app's Settings, setup, an admin screen; the caller checks who may), relayed to the tray,
    then the tray's state read again and shown. None when the tray kept it, else the text to show. From source there
    is no switch: FROM_SOURCE, nothing asked."""
    from .modules import owned
    if not isinstance(on, bool):
        raise ValueError("auto must be true or false")
    if not installed():
        return FROM_SOURCE
    try:
        await owned(app, "updates", asyncio.get_running_loop().run_in_executor(None, set_auto, on))
    except UpdateError as e:
        print("update switch: %s" % e)
        return e.text()
    await refresh(app)
    return None


async def check_loop(app):
    """The module's task: show the tray's update state, read every POLL_EVERY s over the loopback link. It never
    checks the release feed and never installs: the tray's own switch decides about checks, and a person about
    installs. From source: nothing to read."""
    await refresh(app)
    if not installed():
        await asyncio.Event().wait()              # until the module goes off
    while True:
        await asyncio.sleep(POLL_EVERY)
        if not app["updates"].busy:
            await refresh(app)


async def publish_view(app):
    from .server import publish
    await publish(app, app["updates"].view())


async def start_install(app):
    """The one-click update a person asked for (a screen with admin or the setup page): the tray app asks the feed
    again, downloads and verifies, then stops this server and installs. None when it started, else the text to show."""
    from .modules import Stale, owned
    u = app["updates"]
    if u.busy:
        return "Statspad is already %s." % u.busy
    u.busy = "downloading"
    await publish_view(app)
    try:
        v = await owned(app, "updates", asyncio.get_running_loop().run_in_executor(None, install))
    except Stale:
        u.busy = None
        raise
    except UpdateError as e:
        print("update: %s" % e)
        u.busy = None
        u.note_fail(e)
        await publish_view(app)
        return u.error
    u.busy, u._failed = "installing", None
    u._update()
    print("update: installing Statspad %s; the tray app restarts Statspad" % v)
    await publish_view(app)
    return None
