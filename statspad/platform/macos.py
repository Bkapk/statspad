# SPDX-License-Identifier: AGPL-3.0-or-later
"""macOS adapters (W5). Unit tests use mocked system calls (tests/test_platform.py); the hands-on
checklist is docs/device-test-macos.md, the support table docs/platforms.md.

- Volume: AppleScript (`osascript`, `get volume settings` / `set volume`). No output-device switching.
- Now Playing: AppleScript for Music and Spotify, the two players with a public scripting dictionary. No private
  frameworks (MediaRemote is private and breaks between macOS versions). A player is only asked when `pgrep` finds it
  running, so AppleScript never starts or looks for an app. macOS asks once for Automation permission per player.
- Remote trackpad: Quartz events through pyobjc. Needs Accessibility permission; without it the Remote module shows
  "Needs Accessibility permission" on the setup page instead of failing.
- Autostart: a LaunchAgent plist in ~/Library/LaunchAgents, loaded and unloaded with launchctl.
- Keychain: keyring's own macOS backend (the login keychain); nothing here.
- Stats: psutil, as everywhere. GPU: none (Apple GPUs have no NVML).
- Battery: the Mac's own battery from `pmset -g batt` ("This PC"). Wireless mice, keyboards and controllers: not yet.
- Media and volume keys (a button's play/pause, next, previous, stop, volume up/down, mute): AppleScript to the player
  that is running (Music, Spotify) and `set volume`; with no player running, the system media key (a Quartz event,
  needs Accessibility permission).
- Hotkeys and Lock PC (Ctrl+Cmd+Q): Quartz key events, Accessibility permission. Windows' virtual-key codes come in
  (server.parse_combo) and are mapped to macOS key codes here.
- Open windows: Quartz CGWindowListCopyWindowInfo (on-screen, layer 0). Titles need Screen Recording permission
  (macOS 10.15+); without it the app name is shown instead. Nothing here asks for that permission: only the guide
  in the PC app does. Focus: NSRunningApplication.activate; with Accessibility also the AX raise of that window.
- Clipboard: NSPasteboard text. Password-manager items (org.nspasteboard.ConcealedType / TransientType) are skipped.
- Macro steps: `open -a <app path>` (apps found in the Applications folders), `open -- <url>` (http/https only, checked
  by statspad/macros.py).
- System voices: not on macOS yet.
"""
import importlib
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path

from . import absent, bounded, failed, ok

NAME = "macOS"
KEYCHAIN = "macOS Keychain"
OWN_KEYS_IN_FILE = True
AUDIO_NEEDS = "Needs osascript"
ACCESSIBILITY = "Needs Accessibility permission (System Settings > Privacy & Security > Accessibility)"
TIMEOUT = 3
RUN = subprocess.run              # tests replace this; nothing here runs a shell


def osascript(script):
    """Runs one AppleScript and returns its text, or raises OSError with AppleScript's message."""
    timeout = bounded(TIMEOUT)        # inside a macro, the rest of its 10 s is the most this may take (none: refused)
    try:
        r = RUN(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise OSError("osascript failed: %s" % type(e).__name__)
    if r.returncode != 0:
        raise OSError((r.stderr or "osascript failed").strip()[:200])
    return (r.stdout or "").strip()


# ---------- volume ----------
VOLUME_GET = 'set s to get volume settings\nreturn (output volume of s as text) & "," & (output muted of s as text)'


def parse_volume(out):
    """"62,false" -> {"volume": 62, "muted": False}. "missing value" (an output without a volume, e.g. HDMI): 0."""
    vol, _, muted = (out or "").partition(",")
    try:
        v = max(0, min(100, int(float(vol.strip()))))
    except ValueError:
        v = 0
    return {"volume": v, "muted": muted.strip().lower() == "true"}


class MacAudio:
    """pc.Audio holds the rules (whole numbers 0-100, booleans); this only builds the AppleScript."""

    def get(self):
        return parse_volume(osascript(VOLUME_GET))

    def set_volume(self, v):
        osascript("set volume output volume %d" % int(v))

    def set_mute(self, on):
        osascript("set volume output muted %s" % ("true" if on else "false"))

    def outputs(self):
        return []                 # AppleScript can't list or switch outputs: pc.Audio then refuses every switch

    def set_default(self, dev_id):
        raise ValueError("unknown output")

    def close(self):
        pass


def audio_backend():
    if not has_osascript():
        raise OSError("osascript not found")
    return MacAudio()


def has_osascript():
    return Path("/usr/bin/osascript").exists() or sys.platform != "darwin"


# ---------- Now Playing (Music, Spotify) ----------
PLAYERS = (("Spotify", "Spotify", 1000.0), ("Music", "Apple Music", 1.0))   # process, shown name, duration unit
TRACK = """tell application "%s"
  set st to player state as text
  if st is "stopped" then return "stopped"
  set t to current track
  return st & linefeed & (name of t) & linefeed & (artist of t) & linefeed & (album of t) & linefeed & \
(player position as text) & linefeed & (duration of t as text)
end tell"""
COMMANDS = {"play_pause": "playpause", "play": "play", "pause": "pause", "next": "next track",
            "prev": "previous track"}


def running(process):
    """pgrep by exact name: asks no permission and never starts the app."""
    timeout = bounded(TIMEOUT)                    # in a macro: no more than its time left, and none after the deadline
    try:
        return RUN(["pgrep", "-x", process], capture_output=True, text=True, timeout=timeout).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _num(s):
    try:
        return float((s or "").strip().replace(",", "."))      # AppleScript writes the locale's decimal comma
    except ValueError:
        return 0.0


def parse_track(out, app, unit):
    lines = (out or "").split("\n")
    status = lines[0].strip() if lines else ""
    if status not in ("playing", "paused") or len(lines) < 6:
        return None
    dur = _num(lines[5]) / unit
    pos = min(max(0.0, _num(lines[4])), dur) if dur else 0.0
    return {"type": "media", "app": app, "title": lines[1], "artist": lines[2], "album": lines[3], "status": status,
            "pos": round(pos, 1), "dur": round(dur, 1), "can_seek": dur > 0, "can_next": True, "can_prev": True,
            "art": None, "art_color": None}


class MacMedia:
    """The same interface as media.Media (async read and command); media.Controller runs it on its own thread."""
    art = None
    available = True

    def __init__(self, clock=None):
        import time
        self.clock = clock or time.time
        self.current = None       # (process, unit) of the player read last

    def _read(self):
        found = None
        for process, app, unit in PLAYERS:
            if not running(process):
                continue
            try:
                snap = parse_track(osascript(TRACK % process), app, unit)
            except OSError:
                continue          # no Automation permission yet, or the player is starting
            if snap and (found is None or snap["status"] == "playing" and found[0]["status"] != "playing"):
                found = (snap, process, unit)
        if not found:
            self.current = None
            return {"type": "media", "app": None}
        self.current = found[1:]
        return dict(found[0], at=self.clock())

    async def read(self):
        return self._read()

    async def command(self, op, pos=None):
        # re-checked at every command: AppleScript's `tell application` would start a player that was quit since
        # the last read, so a player no longer running is never addressed (the read finds another one, or none)
        if not self.current or not running(self.current[0]):
            self._read()
        if not self.current:
            return False
        process = self.current[0]
        if op in COMMANDS:
            osascript('tell application "%s" to %s' % (process, COMMANDS[op]))
            return True
        if op == "seek" and isinstance(pos, (int, float)) and not isinstance(pos, bool) and pos >= 0:
            osascript('tell application "%s" to set player position to %s' % (process, ("%.1f" % float(pos))))
            return True
        return False


def media_backend():
    return MacMedia()


# ---------- Remote trackpad (Quartz) ----------
def accessibility_ok():
    """True when this process may post input events (System Settings > Privacy & Security > Accessibility)."""
    try:
        from ApplicationServices import AXIsProcessTrusted
    except ImportError:
        return False
    return bool(AXIsProcessTrusted())


class QuartzInput:
    """remote.Remote holds the limits and the on/off switch; this only posts events. Units as on Windows: pixels
    for moves, 120 per wheel notch for scrolling."""
    WHEEL_PX = 10 / 120           # one Windows wheel notch (120) ~ 10 pixels

    def __init__(self, q):
        self.q = q

    def _pos(self):
        p = self.q.CGEventGetLocation(self.q.CGEventCreate(None))
        return p.x, p.y

    def _post(self, ev):
        self.q.CGEventPost(self.q.kCGHIDEventTap, ev)

    def move(self, dx, dy):
        x, y = self._pos()
        b = self.q.CGDisplayBounds(self.q.CGMainDisplayID())
        nx = min(max(b.origin.x, x + dx), b.origin.x + b.size.width - 1)
        ny = min(max(b.origin.y, y + dy), b.origin.y + b.size.height - 1)
        self._post(self.q.CGEventCreateMouseEvent(None, self.q.kCGEventMouseMoved, (nx, ny), self.q.kCGMouseButtonLeft))

    def click(self, button, n):
        q, at = self.q, self._pos()
        down, up, btn = ((q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp, q.kCGMouseButtonLeft) if button == "left"
                         else (q.kCGEventRightMouseDown, q.kCGEventRightMouseUp, q.kCGMouseButtonRight))
        for i in range(1, n + 1):
            for kind in (down, up):
                ev = q.CGEventCreateMouseEvent(None, kind, at, btn)
                q.CGEventSetIntegerValueField(ev, q.kCGMouseEventClickState, i)   # 2 = a double click
                self._post(ev)

    def scroll(self, dy, dx):
        py, px = int(round(dy * self.WHEEL_PX)), int(round(dx * self.WHEEL_PX))
        if py or px:
            self._post(self.q.CGEventCreateScrollWheelEvent(None, self.q.kCGScrollEventUnitPixel, 2, py, px))

    def type(self, text):
        for chunk in unicode_chunks(text):
            n = len(chunk.encode("utf-16-le")) // 2
            for down in (True, False):
                ev = self.q.CGEventCreateKeyboardEvent(None, 0, down)
                self.q.CGEventKeyboardSetUnicodeString(ev, n, chunk)
                self._post(ev)


def unicode_chunks(text, units=20):
    """Text in pieces of at most `units` UTF-16 units (what one keyboard event carries), cut between code points: a
    character outside the BMP (an emoji: two units) is never split into two lone surrogates."""
    out, cur, n = [], "", 0
    for ch in text:
        w = 2 if ord(ch) > 0xFFFF else 1
        if n + w > units:
            out.append(cur)
            cur, n = "", 0
        cur += ch
        n += w
    if cur:
        out.append(cur)
    return out


def input_backend():
    try:
        import Quartz
    except ImportError:
        return None, "Needs the pyobjc Quartz package"
    if not accessibility_ok():
        return None, ACCESSIBILITY
    return QuartzInput(Quartz), None


# ---------- the Mac's own battery (pmset) ----------
BATT = re.compile(r"InternalBattery[^\t\n]*\t\s*(\d{1,3})%;\s*([^;\n]+?)\s*;\s*([^\n]*)")
LEFT = re.compile(r"(\d{1,3}):(\d{2}) remaining")


def parse_pmset(out):
    """`pmset -g batt` -> the "This PC" row (the same shape as battery.pc_battery on Windows), or None when there is
    no internal battery (a Mac mini, an iMac: only "Now drawing from 'AC Power'") or the text isn't understood.
    States: discharging, charging, finishing charge, charged, "AC attached; not charging" (optimised charging)."""
    m = BATT.search(out or "")
    if not m:
        return None
    pct = int(m.group(1))
    if pct > 100:                 # not a real reading: leave the row out, never clamp it into "100 %, full"
        return None
    state, rest = m.group(2).strip().lower(), m.group(3)
    if re.search(r"present:\s*false", rest, re.I):           # a removed or failed battery: no battery, not "0 %"
        return None
    ac = "'AC Power'" in out or state.startswith("ac attached")
    full = state == "charged" or (ac and pct >= 100)
    charging = not full and state in ("charging", "finishing charge")
    left = None
    t = LEFT.search(rest)
    if state == "discharging" and t:
        mins = int(t.group(1)) * 60 + int(t.group(2))
        left = mins if 0 < mins < 48 * 60 else None     # "(no estimate)", "0:00", 48 h or more: none (as on Windows)
    return {"id": "pc", "name": "This PC", "kind": "laptop", "pct": pct, "charging": charging, "full": full,
            "left": left, "source": "pmset"}


def pc_battery():
    """The Mac's own battery, or None (no battery, or pmset couldn't run)."""
    try:
        r = RUN(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_pmset(r.stdout) if r.returncode == 0 else None


# ---------- media and volume keys (a button's "media" or "volume" key) ----------
KEYS = {0xB3: "play_pause", 0xB0: "next", 0xB1: "prev", 0xB2: "stop", 0xAF: "vol_up", 0xAE: "vol_down", 0xAD: "mute"}
STEP = 6                          # one macOS volume-key step is 1/16 (6.25 %)
VOLUME_KEYS = {
    "vol_up": "set v to (output volume of (get volume settings)) + %d\nif v > 100 then set v to 100\n"
              "set volume output volume v\nset volume output muted false" % STEP,
    "vol_down": "set v to (output volume of (get volume settings)) - %d\nif v < 0 then set v to 0\n"
                "set volume output volume v" % STEP,
    "mute": "set volume output muted not (output muted of (get volume settings))",
}
PLAYER_KEYS = {"play_pause": "playpause", "next": "next track", "prev": "previous track", "stop": "pause"}
NX_KEYS = {"play_pause": 16, "next": 17, "prev": 18}      # NX_KEYTYPE_PLAY, _NEXT, _PREVIOUS (IOKit hidsystem)


def nx_data(key, down):
    """data1 of a system-defined (NX_SUBTYPE_AUX_CONTROL_BUTTONS) event: the key, then 0xA down or 0xB up."""
    return (key << 16) | ((0xA if down else 0xB) << 8)


def post_nx(key):
    """The system media key, as the keyboard's own play/next/previous keys send it: down, then up."""
    try:
        import AppKit
        import Quartz
    except ImportError:
        raise OSError("Needs the pyobjc AppKit and Quartz packages")
    if not accessibility_ok():
        raise OSError(ACCESSIBILITY)
    make = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_
    for down in (True, False):
        # 14: NSEventTypeSystemDefined; subtype 8: NX_SUBTYPE_AUX_CONTROL_BUTTONS
        ev = make(14, (0, 0), 0xA00 if down else 0xB00, 0, 0, None, 8, nx_data(key, down), -1)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev.CGEvent())


def media_key(name, media=None):
    """One media or volume key. Volume: `set volume` (no permission). Play, next, previous, stop: AppleScript to the
    player that is running (MacMedia's choice: the playing one first; never starts a player); none running: the system
    media key."""
    if name in VOLUME_KEYS:
        osascript(VOLUME_KEYS[name])
        return
    m = media or MacMedia()
    m._read()
    if m.current:
        osascript('tell application "%s" to %s' % (m.current[0], PLAYER_KEYS[name]))
        return
    if name in NX_KEYS:
        bounded(0)                                # the probes may have used the last of the time
        post_nx(NX_KEYS[name])
        return
    raise OSError("No music player is running")


# ---------- the rest ----------
def speech_engine():
    raise OSError("no macOS system voices yet (Piper works)")


def boost_thread():
    pass


# ---------- open windows (Quartz) ----------
SKIP_OWNERS = {"Window Server", "Dock", "SystemUIServer", "Control Center", "Notification Center", "Spotlight",
               "WindowManager", "Statspad"}
MIN_SIDE = 40


class MacWindows:
    """pc.Windows holds the rules (only a handle in a fresh list can be focused); this lists and raises. ids are
    CGWindowIDs; the owner's pid is remembered from the last list()."""

    def __init__(self, q=None, ws=None, ax=None):
        self.q, self.ws, self.ax = q, ws, ax
        self.pids, self.titles = {}, {}

    def _mods(self):
        if self.q is None:
            import Quartz
            self.q = Quartz
        if self.ws is None:
            import AppKit
            self.ws = AppKit
        return self.q, self.ws

    def list(self):
        q, ak = self._mods()
        info = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements,
                                            q.kCGNullWindowID) or []
        front = ak.NSWorkspace.sharedWorkspace().frontmostApplication()
        fpid = int(front.processIdentifier()) if front else None
        out, seen, pids, titles, active_set = [], set(), {}, {}, False
        for w in info:                      # front to back
            if int(w.get("kCGWindowLayer", 1)) != 0 or float(w.get("kCGWindowAlpha", 1)) <= 0:
                continue
            b = w.get("kCGWindowBounds") or {}
            if float(b.get("Width", 0)) < MIN_SIDE or float(b.get("Height", 0)) < MIN_SIDE:
                continue
            owner = str(w.get("kCGWindowOwnerName") or "")
            pid = int(w.get("kCGWindowOwnerPID", 0))
            if not owner or owner in SKIP_OWNERS or pid == os.getpid():
                continue
            title = str(w.get("kCGWindowName") or "")
            if not title:                   # no Screen Recording permission (or an untitled window): one row per app
                if pid in seen:
                    continue
            seen.add(pid)
            wid = int(w.get("kCGWindowNumber", 0))
            is_front = pid == fpid and not active_set
            active_set = active_set or is_front
            pids[wid] = pid
            titles[wid] = title
            out.append({"id": wid, "title": (title or owner)[:120], "app": owner[:40], "exe": owner.lower(),
                        "active": is_front, "min": False})
        self.pids, self.titles = pids, titles
        return out

    def focus(self, h):
        pid = self.pids.get(h)
        if pid is None:
            return False
        _, ak = self._mods()
        app = ak.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is None:
            return False
        done = bool(app.activateWithOptions_(2))        # NSApplicationActivateIgnoringOtherApps
        if accessibility_ok():
            try:
                self._raise(pid, h)
            except Exception:
                pass                                     # the app is in front either way
        return done

    def _raise(self, pid, wid):
        """Raise that one window of the app (AX). The AX window is matched to the CG one by title."""
        ax = self.ax
        if ax is None:
            import ApplicationServices as ax
        title = self.titles.get(wid) or None          # "" (no title readable): the app's first window
        el = ax.AXUIElementCreateApplication(pid)
        err, wins = ax.AXUIElementCopyAttributeValue(el, "AXWindows", None)
        if err or not wins:
            return
        for w in wins:
            e2, t = ax.AXUIElementCopyAttributeValue(w, "AXTitle", None)
            if not e2 and (title is None or t == title):
                ax.AXUIElementPerformAction(w, "AXRaise")
                return

    def icon_png(self, h, size=32):
        return None


def windows_backend():
    for name in ("Quartz", "AppKit"):                  # ImportError: the windows module shows "Not available on this PC"
        importlib.import_module(name)
    return MacWindows()


# ---------- clipboard (NSPasteboard) ----------
PRIVATE_TYPES = ("org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType")


class MacClipboard:
    """Text only. An item a password manager marked concealed or transient reads as empty."""

    def __init__(self, ak=None):
        if ak is None:
            import AppKit as ak
        self.ak = ak

    def _pb(self):
        return self.ak.NSPasteboard.generalPasteboard()

    def seq(self):
        return int(self._pb().changeCount())

    def get(self):
        pb = self._pb()
        types = [str(t) for t in (pb.types() or [])]
        if any(t in types for t in PRIVATE_TYPES):
            return ""
        t = pb.stringForType_(self.ak.NSPasteboardTypeString)
        return str(t) if t is not None else ""

    def set(self, text):
        pb = self._pb()
        pb.clearContents()
        if not pb.setString_forType_(text, self.ak.NSPasteboardTypeString):
            raise OSError("clipboard write failed")


def clipboard_backend():
    importlib.import_module("AppKit")
    return MacClipboard()


def gpu_sources():
    return ()


# Windows virtual-key code (what server.parse_combo makes) -> CGEvent flag, and -> macOS key code (ANSI layout)
MOD_FLAGS = {0x11: 0x40000, 0x10: 0x20000, 0x12: 0x80000, 0x5B: 0x100000}   # ctrl, shift, alt = option, win = command
_LETTERS = dict(zip("ASDFHGZXCVBQWERYT", (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17)))
_LETTERS.update(zip("OUIPLJKNM", (31, 32, 34, 35, 37, 38, 40, 45, 46)))
_DIGITS = dict(zip("1234567890", (18, 19, 20, 21, 23, 22, 26, 28, 25, 29)))
KEYCODES = {ord(c): v for c, v in list(_LETTERS.items()) + list(_DIGITS.items())}
KEYCODES.update({0x0D: 36, 0x09: 48, 0x20: 49, 0x08: 51, 0x1B: 53, 0x2E: 117, 0x24: 115, 0x23: 119, 0x21: 116,
                 0x22: 121, 0x25: 123, 0x27: 124, 0x28: 125, 0x26: 126})
KEYCODES.update({0x70 + i: c for i, c in enumerate((122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111,
                                                    105, 107, 113, 106, 64, 79, 80, 90))})   # F1-F20


def key_event(vks):
    """(mac key code, CGEvent flags) for a combination of Windows virtual keys: modifiers plus one key."""
    flags = 0
    keys = []
    for v in vks:
        if v in MOD_FLAGS:
            flags |= MOD_FLAGS[v]
        else:
            keys.append(v)
    if len(keys) != 1 or keys[0] not in KEYCODES:
        raise OSError("That key isn't available on macOS")
    return KEYCODES[keys[0]], flags


def post_key(code, flags):
    try:
        import Quartz
    except ImportError:
        raise OSError("Needs the pyobjc Quartz package")
    if not accessibility_ok():
        raise OSError(ACCESSIBILITY)
    for down in (True, False):
        ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(ev, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


def press(vks, ext=()):
    """A button's keys (Windows virtual keys, as server.parse_combo makes them). One media or volume key goes the
    media route; anything else is posted as a Quartz key event (needs Accessibility)."""
    if len(vks) == 1 and vks[0] in KEYS:
        media_key(KEYS[vks[0]])
        return
    post_key(*key_event(vks))


def lock():
    """Lock the screen: Ctrl+Cmd+Q, the system's own shortcut (needs Accessibility)."""
    post_key(KEYCODES[ord("Q")], MOD_FLAGS[0x11] | MOD_FLAGS[0x5B])


ACCESSIBILITY_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"   # constant


def open_accessibility_settings():
    """System Settings at Privacy & Security > Accessibility. The URL is fixed; nothing a screen sends goes in."""
    subprocess.Popen(["open", ACCESSIBILITY_URL], shell=False)


SCREEN_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"     # constant


def open_screen_recording_settings():
    """System Settings at Screen Recording (the guide's optional "Allow window titles"). Fixed URL. Opening the pane
    does not show macOS's own prompt; nothing in Statspad calls the API that does."""
    subprocess.Popen(["open", SCREEN_URL], shell=False)


def screen_recording_ok():
    """Whether window titles are readable: CGPreflightScreenCaptureAccess only checks, it never prompts."""
    try:
        from Quartz import CGPreflightScreenCaptureAccess
    except ImportError:
        return False
    return bool(CGPreflightScreenCaptureAccess())


def open_url(url):
    """The default browser opens an http(s) URL that statspad/macros.py already cleaned. `--` ends the options."""
    subprocess.Popen(["open", "--", url], shell=False)


APP_DIRS = ("/Applications", "/Applications/Utilities", "/System/Applications", "/System/Applications/Utilities")


def apps():
    """{name: path} of the installed apps (.app folders one level deep in the Applications folders)."""
    out = {}
    for d in APP_DIRS + (str(Path.home() / "Applications"),):
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            if n.endswith(".app") and len(n) > 4:
                out.setdefault(n[:-4], d.rstrip("/") + "/" + n)
    return out


def open_app(path):
    """`open -a` an app path that apps() returned (absolute, so never read as an option)."""
    subprocess.Popen(["open", "-a", str(path)], shell=False)


def launch(cmd, cwd=None):
    """A launch button: the program and its arguments, no shell."""
    subprocess.Popen(cmd, shell=False, cwd=cwd)


def open_folder(path):
    """Show a folder in Finder (the app window's "Open data folder"). Only an existing folder."""
    if not os.path.isdir(path):
        raise OSError("%s isn't a folder" % path)
    subprocess.Popen(["open", "--", str(path)], shell=False)


# ---------- autostart: a LaunchAgent ----------
LABEL = "statspad"


def plist(python, args, workdir, log):
    """The LaunchAgent: run at sign-in, in the user's own (Aqua) session, not kept alive (`statspad stop` stays
    stopped), output to a log in the data folder."""
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [str(python)] + [str(a) for a in args],
        "WorkingDirectory": str(workdir),
        "RunAtLoad": True,
        "KeepAlive": False,
        "LimitLoadToSessionType": "Aqua",
        "ProcessType": "Interactive",
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "EnvironmentVariables": {"STATSPAD_NO_BROWSER": "1"},
    })


LAUNCHCTL_TIMEOUT = 10
NOT_FOUND = 113                   # `launchctl print`'s exit for "Could not find service ... in domain"


class LaunchAgent:
    """get() and set(on) return an Op (statspad.platform): ok, absent (verified) or failed with the reason. A plist
    is only deleted after launchctl confirmed the job is not loaded (`launchctl print` answered "not found")."""

    def __init__(self, home=None, run=None, python=None, args=None, workdir=None, uid=None):
        self.dir = Path(home or Path.home()) / "Library" / "LaunchAgents"
        self.path = self.dir / (LABEL + ".plist")
        self.run = run or RUN
        self.python, self.args, self.workdir = python, args, workdir
        self.uid = uid if uid is not None else (os.getuid() if hasattr(os, "getuid") else None)

    def get(self):
        """ok when the plist is there (autostart on), absent when it isn't, failed when that can't be read."""
        try:
            self.path.stat()
        except FileNotFoundError:
            return absent()
        except OSError as e:
            return failed("couldn't read %s: %s" % (self.path, e))
        return ok()

    def _launchctl(self, *a):
        """(exit code, output), or (None, reason) when launchctl couldn't run or timed out."""
        try:
            r = self.run(["launchctl"] + list(a), capture_output=True, text=True, timeout=LAUNCHCTL_TIMEOUT)
        except subprocess.TimeoutExpired:
            return None, "launchctl %s timed out after %d s" % (a[0], LAUNCHCTL_TIMEOUT)
        except OSError as e:
            return None, "launchctl couldn't run: %s" % (str(e)[:160] or type(e).__name__)
        return r.returncode, ((r.stdout or "") + "\n" + (r.stderr or "")).strip()

    @staticmethod
    def _said(code, out):
        return (out.splitlines()[-1][:160] if out else "exit %d" % code) if code is not None else out

    def loaded(self):
        """`launchctl print gui/<uid>/statspad`, by exit code only (its text is no interface): 0 is loaded (ok),
        113 is launchd's "not found" (absent), anything else or a timeout is failed."""
        if self.uid is None:
            return failed("couldn't ask launchctl whether the job is loaded: no user id on this system")
        code, out = self._launchctl("print", "gui/%d/%s" % (self.uid, LABEL))
        if code == 0:
            return ok()
        if code == NOT_FOUND:
            return absent()
        return failed("couldn't ask launchctl whether the job is loaded: %s" % self._said(code, out))

    def _remove(self, done):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            return failed("the job is unloaded, but %s couldn't be deleted: %s" % (self.path, e))
        return done

    def set(self, on):
        """on: write and load the plist. off: unload, then delete it. Never deletes the plist unless the job is
        verified not loaded: a failed print, unload or load keeps it (it is what a retry, or `launchctl unload`,
        needs). Returns ok, absent (off, and there was nothing to remove) or failed(reason)."""
        if not on:
            there = self.get()
            if not there.is_ok:
                return there                          # absent: already off; failed: can't tell, touch nothing
            job = self.loaded()
            if job.is_failed:
                return failed("%s. The LaunchAgent stays at %s" % (job.reason, self.path))
            if job.is_ok:
                code, out = self._launchctl("unload", "-w", str(self.path))
                after = self.loaded()                 # launchctl's exit code alone is never the proof
                if code != 0 or not after.is_absent:
                    return failed("launchctl couldn't unload %s: %s. The LaunchAgent stays" % (
                        self.path, self._said(code, out) if code != 0 else after.reason or "it is still loaded"))
            return self._remove(ok())
        from .. import cli, paths
        data = paths.data_dir()
        try:
            data.mkdir(parents=True, exist_ok=True)
            # the same pinned data folder, config and port as the Windows task; `run` (the supervisor is Windows-only)
            args = self.args or ["run" if a == "supervise" else a for a in cli.task_args()]
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            # from source: this Python (-m statspad is in args); the installed app: its own program
            prog = self.python or paths.launcher()[0]
            tmp.write_bytes(plist(prog, args, self.workdir or data, data / "statspad.log"))
            os.chmod(tmp, 0o644)      # not the umask's: a group- or world-writable plist is one launchd refuses
            os.replace(tmp, self.path)
        except OSError as e:
            return failed("couldn't write %s: %s" % (self.path, e))
        code, out = self._launchctl("load", "-w", str(self.path))
        job = self.loaded()                           # the proof; a timed-out or refused load may still have loaded it
        if code == 0 and job.is_ok:
            return ok()
        why = "launchctl refused the LaunchAgent: %s" % self._said(code, out) if code != 0 else \
            "launchd doesn't show the LaunchAgent as loaded" if job.is_absent else \
            "couldn't confirm that the LaunchAgent loaded"
        if job.is_absent:
            return self._remove(failed(why + ". Nothing was left installed"))
        return failed("%s. The LaunchAgent stays at %s (%s); run `statspad autostart off` to remove it"
                      % (why, self.path, "it is loaded" if job.is_ok else job.reason))


def autostart():
    return LaunchAgent()
