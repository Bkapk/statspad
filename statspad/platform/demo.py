# SPDX-License-Identifier: AGPL-3.0-or-later
"""The demo's adapter (`statspad demo`): the same names as windows.py, macos.py and other.py, and nothing reaches the
PC. While the demo runs, platform.features() returns this module for every platform, so anything that builds or
rebuilds a button, a backend or autostart (make_app, setup's save, Settings, a module turned on) gets these.

Keys, Lock PC and app launches only print and are recorded in CALLS (tests read it). Volume, windows, clipboard and
the Remote trackpad are the in-memory stand-ins; Now Playing is the demo's made-up player; there are no system
voices and no GPU readers; autostart is a flag in memory. This module imports no real adapter."""
NAME = "the demo"
KEYCHAIN = "the demo's in-memory keychain"
OWN_KEYS_IN_FILE = False
AUDIO_NEEDS = "Not in the demo"
CALLS = []          # what would have run, oldest first (kept short)


def _did(what):
    CALLS.append(what)
    del CALLS[:-100]
    print("demo: %s (nothing runs in the demo)" % what)


def audio_backend():
    from ..pc import FakeAudio
    return FakeAudio()


def windows_backend():
    from ..pc import FakeWindows
    return FakeWindows()


def clipboard_backend():
    from ..pc import FakeClipboard
    return FakeClipboard()


def input_backend():
    from ..remote import FakeInput
    return FakeInput(), None


def media_backend():
    from ..demo import Media
    return Media()


def speech_engine():
    raise OSError("no system voices in the demo")


def boost_thread():
    pass


def gpu_sources():
    return ()


def press(vks, ext=()):
    _did("keys %s" % "+".join("%#04x" % v for v in vks))


def lock():
    _did("Lock PC")


def launch(cmd, cwd=None):
    _did("open %s" % str(cmd[0]).replace("\\", "/").rsplit("/", 1)[-1][:60] if cmd else "open")


def open_url(url):
    _did("open a web address")


def apps():
    return {"Notes": "demo"}


def open_app(path):
    _did("open an app")


def open_accessibility_settings():
    _did("open Accessibility settings")


def open_screen_recording_settings():
    _did("open Screen Recording settings")


def open_folder(path):
    _did("show the data folder")


def firewall_rule():
    from . import ok
    return ok("the demo's")


class Autostart:
    def __init__(self):
        self.on = False

    def get(self):
        from . import absent, ok
        return ok() if self.on else absent()

    def set(self, on):
        from . import absent, ok
        was, self.on = self.on, bool(on)
        _did("start with the PC %s" % ("on" if on else "off"))
        return ok() if on or was else absent()


def autostart():
    return Autostart()
