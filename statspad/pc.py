# SPDX-License-Identifier: AGPL-3.0-or-later
"""PC controls behind the Home tiles: master volume, audio output, open windows, clipboard.

Every control is split in two: a small backend that talks to the OS (this OS's adapter in statspad/platform/:
pycaw/COM and user32 on Windows, AppleScript on macOS), and a wrapper here that holds the rules. This file is
platform-neutral. The rules are the security boundary:
  * an audio output can only be made default if its id is in a list the server just enumerated;
  * a window can only be focused if its handle is in a list the server just enumerated;
  * clipboard text is plain text, at most CLIP_MAX characters, no NUL;
  * volume is a whole number 0-100.
The iPad never sends anything that is run, opened or looked up by name.

STATSPAD_FAKE_PC=1 swaps in stand-in backends (fake devices, windows, clipboard) so tests and
screenshots never touch the real PC or show its real window titles or clipboard.
"""
import threading

from . import paths

CLIP_MAX = 10000
def fake():
    return paths.env("FAKE_PC") == "1"


def clamp_volume(v):
    """0-100 whole number, or ValueError. Booleans and strings are not volumes."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or not 0 <= v <= 100:
        raise ValueError("volume must be 0-100")
    return int(round(v))


def clean_clip(text):
    if not isinstance(text, str) or not text or len(text) > CLIP_MAX or "\x00" in text:
        raise ValueError("clipboard text must be 1-%d characters" % CLIP_MAX)
    return text


# ---------------------------------------------------------------- audio
class FakeAudio:
    def __init__(self):
        self.vol, self.muted, self.calls = 62, False, []
        self.devs = [{"id": "{0.0.0.00000000}.{fake-1}", "name": "Speakers (Studio Monitors)"},
                     {"id": "{0.0.0.00000000}.{fake-2}", "name": "Headphones (USB Audio)"},
                     {"id": "{0.0.0.00000000}.{fake-3}", "name": "Display Audio (LG UltraFine)"}]
        self.default = self.devs[0]["id"]

    def get(self):
        return {"volume": self.vol, "muted": self.muted}

    def set_volume(self, v):
        self.calls.append(("volume", v))
        self.vol = v
        if v > 0:
            self.muted = False

    def set_mute(self, on):
        self.calls.append(("mute", on))
        self.muted = on

    def outputs(self):
        return [dict(d, default=d["id"] == self.default) for d in self.devs]

    def set_default(self, dev_id):
        self.calls.append(("default", dev_id))
        self.default = dev_id

    def close(self):
        pass


class Audio:
    """The rules around a backend. Thread-safe; call from an executor."""

    def __init__(self, backend):
        self.b = backend
        self.lock = threading.Lock()

    def state(self, with_outputs=True):
        with self.lock:
            s = self.b.get()
            if with_outputs:
                s["outputs"] = self.b.outputs()
            return s

    def set_volume(self, v):
        v = clamp_volume(v)
        with self.lock:
            self.b.set_volume(v)
            return self.b.get()

    def set_mute(self, on):
        if not isinstance(on, bool):
            raise ValueError("mute must be true or false")
        with self.lock:
            self.b.set_mute(on)
            return self.b.get()

    def set_default(self, dev_id):
        """Only an id from a fresh enumeration of active playback devices is accepted."""
        if not isinstance(dev_id, str) or len(dev_id) > 200:
            raise ValueError("unknown output")
        with self.lock:
            known = {d["id"] for d in self.b.outputs()}
            if dev_id not in known:
                raise ValueError("unknown output")
            self.b.set_default(dev_id)
            return self.b.outputs()

    def close(self):
        self.b.close()


# ---------------------------------------------------------------- windows
class FakeWindows:
    def __init__(self):
        self.calls = []
        self.items = [{"id": 1001, "title": "Weekly report.docx - Word", "app": "WINWORD", "exe": "winword.exe"},
                      {"id": 1002, "title": "Inbox - Mail", "app": "olk", "exe": "olk.exe"},
                      {"id": 1003, "title": "Project board - Browser", "app": "msedge", "exe": "msedge.exe"},
                      {"id": 1004, "title": "Terminal", "app": "WindowsTerminal", "exe": "windowsterminal.exe"},
                      {"id": 1005, "title": "Spotify", "app": "Spotify", "exe": "spotify.exe"},
                      {"id": 1006, "title": "Explorer - Downloads", "app": "explorer", "exe": "explorer.exe"}]
        self.active = 1003

    def list(self):
        return [dict(w, active=w["id"] == self.active, min=False) for w in self.items]

    def focus(self, h):
        self.calls.append(("focus", h))
        self.active = h
        return True

    def icon_png(self, h, size=32):
        return None


class Windows:
    def __init__(self, backend):
        self.b = backend
        self.lock = threading.Lock()
        self.icons = {}  # exe -> png bytes or None

    def list(self):
        with self.lock:
            return [{k: w[k] for k in ("id", "title", "app", "active", "min")} for w in self.b.list()]

    def _fresh(self, h):
        if isinstance(h, bool) or not isinstance(h, int):
            raise ValueError("unknown window")
        for w in self.b.list():
            if w["id"] == h:
                return w
        raise ValueError("unknown window")

    def focus(self, h):
        """Only a handle that is in a fresh enumeration right now can be focused."""
        with self.lock:
            self._fresh(h)
            return self.b.focus(h)

    def icon(self, h):
        with self.lock:
            w = self._fresh(h)
            key = w.get("exe") or str(h)
            if key not in self.icons:
                try:
                    self.icons[key] = self.b.icon_png(h)
                except Exception:
                    self.icons[key] = None
                if len(self.icons) > 200:
                    self.icons.clear()
            return self.icons[key]


# ---------------------------------------------------------------- clipboard
class FakeClipboard:
    def __init__(self):
        self.text, self.n = "Meeting moved to 15:30, room 2B.", 1

    def seq(self):
        return self.n

    def get(self):
        return self.text

    def set(self, text):
        self.text, self.n = text, self.n + 1


class Clipboard:
    def __init__(self, backend):
        self.b = backend
        self.last_seq = None

    def changed(self):
        s = self.b.seq()
        if s != self.last_seq:
            self.last_seq = s
            return True
        return False

    def get(self):
        t = self.b.get()
        if t is None:
            return None
        return t[:CLIP_MAX]

    def set(self, text):
        self.b.set(clean_clip(text))


def make():
    """(audio, windows, clipboard): this OS's backends (statspad.platform), stand-ins with STATSPAD_FAKE_PC=1;
    None where unavailable."""
    if fake():
        return Audio(FakeAudio()), Windows(FakeWindows()), Clipboard(FakeClipboard())
    from . import platform
    osf = platform.features()
    audio = wins = clip = None
    try:
        audio = Audio(osf.audio_backend())
    except Exception as e:
        print("audio control off (%s)" % str(e)[:100])
    try:
        w, c = osf.windows_backend(), osf.clipboard_backend()
        wins = Windows(w) if w else None
        clip = Clipboard(c) if c else None
    except Exception as e:
        print("windows/clipboard off (%s)" % str(e)[:100])
    return audio, wins, clip
