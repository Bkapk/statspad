# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where Statspad finds its page and keeps its files.

The page (web/index.html) ships inside the package when installed from a wheel, and sits next to the package in a
source checkout. Everything the app writes (config.json, pairing.json, settings.json, todo.json, .assistant/, voices/,
logs/) lives in one per-user data folder, never next to the code:

    Windows   %APPDATA%\\Statspad
    macOS     ~/Library/Application Support/Statspad
    other     $XDG_CONFIG_HOME/statspad (default ~/.config/statspad)

Environment overrides (the older DECK_* names still work): STATSPAD_DATA (the data folder), STATSPAD_CONFIG (the
config file), STATSPAD_PORT, STATSPAD_KEYRING=off (secrets in a file, for tests), STATSPAD_FAKE_PC=1 (stand-in devices for tests and demos).
"""
import os
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
EXAMPLE_CONFIG = PACKAGE / "config.example.json"
DEFAULT_PORT = 8790
APP = "Statspad"


def env(name, default=None):
    """STATSPAD_<name>, else the older DECK_<name>, else default."""
    return os.environ.get("STATSPAD_" + name) or os.environ.get("DECK_" + name) or default


FROZEN_NAMES = ("statspad", "statspad.exe")    # the installed app's server program (packaging/statspad.spec)


def frozen():
    """True in the installed app (PyInstaller): there is no Python to run `-m statspad` with, only our programs."""
    return bool(getattr(sys, "frozen", False))


def launcher():
    """The program that runs a statspad command, and what comes before the command. From source:
    [python, "-m", "statspad"]. In the installed app: its own program (statspad.exe, the one on PATH; the tray app
    starts it with no console window)."""
    exe = Path(sys.executable)
    if not frozen():
        return [str(exe), "-m", "statspad"]
    return [str(exe)]


def web_dir():
    installed = PACKAGE / "web"
    return installed if (installed / "index.html").is_file() else PACKAGE.parent / "web"


def default_data_dir():
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / APP
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP.lower()


def data_dir():
    return Path(env("DATA") or default_data_dir())


def config_path():
    return Path(env("CONFIG") or data_dir() / "config.json")


def logs_dir():
    return data_dir() / "logs"


def write_atomic(path, data):
    """Write str/bytes to `path` via a temp file that is on disk before it replaces the old one: a power cut leaves
    the old file or the new one, never an empty file."""
    path = Path(path)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        f.write(data.encode("utf-8") if isinstance(data, str) else data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
