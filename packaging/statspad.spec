# SPDX-License-Identifier: AGPL-3.0-or-later
# PyInstaller, one folder (onedir: starts fast, no unpacking to %TEMP% on each start): the server the tray app
# bundles as its sidecar (desktop/, tauri.conf.json "resources" -> server/). Build with packaging/build.ps1 or
# packaging/build.sh, not by hand; see docs/releasing.md.
#
# dist/sidecar/Statspad/statspad(.exe) is a console program: the `statspad` command on PATH, and the server the
# tray app runs with `statspad run` (no console window: the tray starts it with CREATE_NO_WINDOW, output piped).
import shutil
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent
WIN, MAC = sys.platform == "win32", sys.platform == "darwin"
sys.path.insert(0, str(ROOT / "packaging"))
import licenses  # noqa: E402
import version_info  # noqa: E402

# statspad.exe's Windows version resource, from statspad/__init__.py, in this build's work folder: made here so that
# every way of building (build.ps1, build.sh, the release workflow's plain PyInstaller call) has it
VERSION_FILE = version_info.write(Path(workpath) / "version.txt", ROOT) if WIN else None

datas = [(str(ROOT / "web"), "statspad/web"),                      # paths.web_dir(): PACKAGE/web
         (str(ROOT / "statspad" / "config.example.json"), "statspad")]
datas += collect_data_files("piper_tts", excludes=["train/**", "img/**", "templates/**", "**/*.c", "**/*.pyi"])
datas += collect_data_files("certifi")                              # cacert.pem, read by statspad/net.py (the frozen Mac app has no CA list)
datas += copy_metadata("keyring")                                   # keyring finds its backends by entry points
for pkg in ("aiohttp", "psutil", "zeroconf", "piper-tts", "onnxruntime"):
    datas += copy_metadata(pkg)

hidden = collect_submodules("statspad")                             # modules imported inside functions, by name
hidden += ["piper", "piper_tts", "piper_tts.voice", "piper_tts.config", "piper_tts.phonemize_espeak",
           "piper_tts.espeakbridge", "sounddevice", "hid", "pynvml", "segno", "icalendar", "recurring_ical_events",
           "zeroconf.asyncio", "keyring.backends", "certifi"]
if WIN:
    hidden += ["keyring.backends.Windows", "comtypes", "comtypes.client", "pycaw.pycaw", "pycaw.constants",
               "winrt.windows.media.control", "winrt.windows.storage.streams",
               "winrt.windows.media.speechsynthesis", "winrt.windows.foundation",
               "winrt.windows.foundation.collections"]
if MAC:
    hidden += ["keyring.backends.macOS", "Quartz", "ApplicationServices", "AppKit", "Foundation", "objc"]

# never in the app: test and build tools, the Piper training code (torch), GUI toolkits
excludes = ["tkinter", "unittest", "pydoc_data", "piper_tts.train", "torch", "lightning", "pytorch_lightning",
            "matplotlib", "IPython", "PyInstaller", "setuptools", "pip"]

a = Analysis([str(ROOT / "packaging" / "entry.py")], pathex=[str(ROOT)], datas=datas, hiddenimports=hidden,
             excludes=excludes, noarchive=False, optimize=0)

# sounddevice brings every PortAudio build: keep only this platform's plain one. The ASIO builds (Steinberg SDK,
# unclear redistribution terms) and the other CPU types never ship.
PORTAUDIO_KEEP = {"libportaudio64bit.dll"} if WIN else {"libportaudio.dylib"} if MAC else set()


def wanted(entry):
    dest = entry[0].replace("\\", "/")
    if "_sounddevice_data/portaudio-binaries/" in dest:
        return dest.rsplit("/", 1)[-1] in PORTAUDIO_KEEP | {"README.md"}
    return True


a.binaries = [e for e in a.binaries if wanted(e)]
a.datas = [e for e in a.datas if wanted(e)]
pyz = PYZ(a.pure)
icon = str(ROOT / "web" / "icons" / "favicon.ico") if WIN else None


def program(name, console):
    return EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, console=console, icon=icon,
               disable_windowed_traceback=False, upx=False, strip=False,
               version=str(VERSION_FILE) if VERSION_FILE else None,
               target_arch=None, codesign_identity=None, entitlements_file=None)


COLLECT(program("statspad", True), a.binaries, a.datas, name="Statspad", upx=False, strip=False)

# the licences, next to statspad.exe (the installer also puts LICENSE, NOTICE and THIRD-PARTY-LICENSES.md in the app
# folder): Statspad's own, the overview and notices, and the full texts of exactly what this build contains
out = Path(DISTPATH) / "Statspad"
for name in ("LICENSE", "NOTICE", "THIRD-PARTY-LICENSES.md"):
    shutil.copyfile(ROOT / name, out / name)
made = licenses.write(out / "THIRD-PARTY-LICENSES-FULL.txt", [e[1] for e in a.pure + a.binaries + a.datas])
print("Licences: %d Python packages, %d Rust crates, %d without a licence file of their own"
      % (made["python"], made["rust"], len(made["missing"])))
