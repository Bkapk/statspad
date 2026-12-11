# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Windows version resource of statspad.exe (what Explorer shows under Properties > Details), made from
statspad/__init__.py at build time. packaging/statspad.spec calls write(), so every build gets it: build.ps1,
build.sh and the release workflow, which runs PyInstaller directly.

    python packaging/version_info.py OUT     write it for this checkout (OUT: a version.txt path)
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = re.compile(r"^(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:-dev\.\d{1,6}|\.dev\d{1,6})?$")

TEMPLATE = """VSVersionInfo(
  ffi=FixedFileInfo(filevers=({nums}), prodvers=({nums}), mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
                    subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [
          StringStruct('CompanyName', 'Statspad'), StringStruct('FileDescription', 'Statspad server'),
          StringStruct('FileVersion', '{ver}'), StringStruct('ProductName', 'Statspad'),
          StringStruct('ProductVersion', '{ver}'), StringStruct('LegalCopyright', 'AGPL-3.0-or-later'),
          StringStruct('OriginalFilename', 'statspad.exe')])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])])])
"""


def source_version(root=ROOT):
    text = (Path(root) / "statspad" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'^__version__ = "([^"]+)"', text, re.M)
    if not m:
        raise ValueError("no __version__ in statspad/__init__.py")
    return m.group(1)


def render(ver):
    """The resource for X.Y.Z, X.Y.Z-dev.N or X.Y.Z.devN (Windows' numeric file version is X,Y,Z,0)."""
    m = VERSION.match(ver)
    if not m:
        raise ValueError("version %r isn't X.Y.Z, X.Y.Z-dev.N or X.Y.Z.devN" % ver)
    return TEMPLATE.format(nums="%s, %s, %s, 0" % m.groups(), ver=ver)


def write(out, root=ROOT):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(source_version(root)), encoding="ascii", newline="\n")
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    print(write(sys.argv[1]))
