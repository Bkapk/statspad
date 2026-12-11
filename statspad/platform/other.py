# SPDX-License-Identifier: AGPL-3.0-or-later
"""Any other OS (Linux): stats, weather, calendar, to-dos, markets, Statsy and the clock work everywhere; the PC
controls have no adapter yet and show as "Not on this OS yet" on the setup page."""
NAME = "this OS"
KEYCHAIN = "the system keychain (Secret Service)"
OWN_KEYS_IN_FILE = False
AUDIO_NEEDS = "Not on this OS yet"


def audio_backend():
    raise OSError("no volume control on this OS yet")


def windows_backend():
    return None


def clipboard_backend():
    return None


def input_backend():
    return None, "Not on this OS yet"


def media_backend():
    from .. import media
    return media.NoMedia()        # available is False: the media task never starts


def speech_engine():
    raise OSError("no system voices on this OS yet (Piper works)")


def boost_thread():
    pass


def gpu_sources():
    return ("nvml", "lhm")        # NVIDIA's library and LibreHardwareMonitor's web server can both exist on Linux


def press(vks, ext=()):
    raise OSError("Hotkeys aren't on this OS yet")


def lock():
    raise OSError("Lock PC isn't on this OS yet")


def launch(cmd, cwd=None):
    """A launch button: the program and its arguments, no shell."""
    import subprocess
    subprocess.Popen(cmd, shell=False, cwd=cwd)


def open_url(url):
    """The default browser opens an http(s) URL that statspad/macros.py already cleaned."""
    import subprocess
    subprocess.Popen(["xdg-open", url], shell=False)


def apps():
    return {}


def open_app(path):
    raise OSError("Apps can't be opened from a button on this OS yet")


def open_accessibility_settings():
    raise OSError("Only on macOS")


def open_screen_recording_settings():
    raise OSError("Only on macOS")


def open_folder(path):
    """Show a folder in the file manager (xdg-open). Only an existing folder."""
    import os
    import subprocess
    if not os.path.isdir(path):
        raise OSError("%s isn't a folder" % path)
    subprocess.Popen(["xdg-open", str(path)], shell=False)


class NoAutostart:
    def get(self):
        from . import absent
        return absent()

    def set(self, on):
        from . import absent, failed
        return failed("Start at sign-in isn't on this OS yet") if on else absent()


def autostart():
    return NoAutostart()
