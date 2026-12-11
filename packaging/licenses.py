# SPDX-License-Identifier: AGPL-3.0-or-later
"""THIRD-PARTY-LICENSES-FULL.txt: the full licence texts and notices of everything a build ships.

packaging/statspad.spec calls write() at every build (build.ps1, build.sh and the release workflow), so the file
always matches the build it ships with:
  - CPython: the LICENSE.txt of the Python the server was built with (with its OpenSSL, libffi, expat ... notices);
  - every Python distribution with at least one file in the bundle (from PyInstaller's own lists, so a package that
    is installed but not collected is left out): its licence, notice and copying files;
  - every Rust crate linked into the tray app for this platform (cargo metadata: normal dependencies of
    statspad-app, proc-macros and build-only crates left out): its licence and notice files.
A component with no licence file of its own gets its declared licence and, for a one-file Python module, the
licence header at the top of its source. THIRD-PARTY-LICENSES.md (the overview) and NOTICE are kept by hand.

    python packaging/licenses.py --rust-only OUT    the Rust part alone (a check; the build writes the whole file)
"""
import json
import os
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# build.ps1 builds a test version from a copy of statspad/, web/ and packaging/: it points here at the real tray app
TAURI = Path(os.environ.get("STATSPAD_TAURI_DIR") or ROOT / "desktop" / "src-tauri")
# licence-like file names: LICENSE, LICENCE-MIT, COPYING.txt, NOTICE, ThirdPartyNotices.txt, UNLICENSE, COPYRIGHT
LICENSE_NAME = re.compile(r"^(un)?licen[cs]e|^copying|^notice|^copyright|^thirdpartynotices|^third[-_]party[-_]notices",
                          re.I)
TOO_BIG = 2_000_000          # bytes: a licence file, not data that happens to be called LICENSE
RULE = "=" * 79


def is_license_file(name):
    return bool(LICENSE_NAME.match(name)) and not name.lower().endswith((".py", ".pyc", ".pyd", ".dll", ".so"))


def read(path):
    data = Path(path).read_bytes()
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n").strip()


def header_comment(path):
    """The licence comment at the top of a one-file module (e.g. pynvml.py), or ''."""
    lines = []
    for line in read(path).splitlines():
        if line.startswith("#"):
            lines.append(line[1:].strip(" "))
        elif lines or line.strip():
            break
    text = "\n".join(lines).strip()
    return text if re.search(r"copyright|licen[cs]e|redistribution", text, re.I) else ""


# ---------- Python ----------

def bundled_distributions(bundled_paths):
    """The installed distributions with at least one file among bundled_paths (PyInstaller's source paths)."""
    wanted = {str(Path(p).resolve()).lower() for p in bundled_paths if p}
    found = []
    for dist in metadata.distributions():
        name = dist.metadata["Name"] or ""
        if not name or name.lower() == "statspad":
            continue
        for f in dist.files or ():
            if str(Path(dist.locate_file(f)).resolve()).lower() in wanted:
                found.append(dist)
                break
    unique = {}
    for d in found:
        unique.setdefault(d.metadata["Name"].lower(), d)
    return sorted(unique.values(), key=lambda d: d.metadata["Name"].lower())


def python_entry(dist):
    """(title, text, has_its_own_file) for one distribution."""
    name, version = dist.metadata["Name"], dist.version
    declared = dist.metadata.get("License-Expression") or (dist.metadata.get("License") or "").strip()
    classifiers = [c.split("::")[-1].strip() for c in dist.metadata.get_all("Classifier") or ()
                   if c.startswith("License ::")]
    parts, seen = [], set()
    for f in dist.files or ():
        path = Path(dist.locate_file(f))
        if not is_license_file(path.name) or "test" in str(f).lower():
            continue
        try:
            if path.stat().st_size > TOO_BIG or path.resolve() in seen:
                continue
        except OSError:
            continue
        seen.add(path.resolve())
        parts.append("--- %s ---\n%s" % (str(f).replace("\\", "/"), read(path)))
    own = bool(parts)
    if not own:
        for f in dist.files or ():
            if "/" not in str(f).replace("\\", "/") and str(f).endswith(".py"):
                text = header_comment(dist.locate_file(f))
                if text:
                    parts.append("--- licence header of %s ---\n%s" % (f, text))
        if declared and "\n" in declared:
            parts.append("--- licence text from the package metadata ---\n%s" % declared)
    summary = declared.splitlines()[0] if declared else ", ".join(classifiers) or "not declared"
    return ("%s %s (Python package; licence: %s)" % (name, version, summary[:120]), "\n\n".join(parts), own)


def cpython_entry():
    lic = Path(sys.base_prefix) / "LICENSE.txt"
    if not lic.is_file():
        lic = Path(sys.base_prefix) / "LICENSE"
    v = "%d.%d.%d" % sys.version_info[:3]
    text = read(lic) if lic.is_file() else ""
    return ("CPython %s (the Python runtime of the server; PSF-2.0 with the notices of its bundled libraries)" % v,
            text, bool(text))


# ---------- Rust ----------

def rust_crates(cargo_dir=TAURI, target=None):
    """The crates linked into the tray app: [(name, version, license, crate folder, licence_file field)]."""
    if target is None:
        host = subprocess.run(["rustc", "-vV"], capture_output=True, encoding="utf-8", check=True).stdout
        target = re.search(r"^host: (\S+)", host, re.M).group(1)
    out = subprocess.run(["cargo", "metadata", "--format-version", "1", "--locked", "--filter-platform", target],
                         cwd=cargo_dir, capture_output=True, encoding="utf-8", check=True).stdout
    meta = json.loads(out)
    packages = {p["id"]: p for p in meta["packages"]}
    nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
    root = meta["resolve"]["root"]

    def proc_macro(pid):
        return any("proc-macro" in t["kind"] for t in packages[pid]["targets"])

    seen, todo = set(), [root]
    while todo:
        pid = todo.pop()
        for dep in nodes[pid]["deps"]:
            normal = any(k.get("kind") is None for k in dep["dep_kinds"])
            if normal and dep["pkg"] not in seen and not proc_macro(dep["pkg"]):
                seen.add(dep["pkg"])
                todo.append(dep["pkg"])
    crates = []
    for pid in seen:
        p = packages[pid]
        crates.append((p["name"], p["version"], p.get("license") or "not declared", Path(p["manifest_path"]).parent,
                       p.get("license_file")))
    return sorted(crates, key=lambda c: (c[0], c[1]))


def rust_entry(crate):
    name, version, lic, folder, license_file = crate
    files = sorted(f for f in folder.iterdir() if f.is_file() and is_license_file(f.name)) if folder.is_dir() else []
    if license_file and (folder / license_file).is_file() and (folder / license_file) not in files:
        files.append(folder / license_file)
    third = folder / "third_party"     # ring: its BoringSSL and other parts keep their notices here
    if third.is_dir():
        files += sorted(f for f in third.rglob("*") if f.is_file() and is_license_file(f.name))
    parts = ["--- %s ---\n%s" % (f.relative_to(folder).as_posix(), read(f)) for f in files
             if f.stat().st_size <= TOO_BIG]
    return ("%s %s (Rust crate; licence: %s)" % (name, version, lic), "\n\n".join(parts), bool(parts))


# ---------- the file ----------

def section(title, entries):
    out = ["", RULE, title, RULE]
    for head, text, own in entries:
        out += ["", "-" * 79, head, "-" * 79, text if text else
                "(no licence file ships with this component: its licence is the one declared above, whose standard "
                "text applies)"]
    return out


def render(py_entries, rust_entries, extra=()):
    lines = ["Statspad: full licence texts and notices of the third-party software in this build", "",
             "Statspad itself is licensed under the GNU Affero General Public License v3.0 or later (LICENSE).",
             "THIRD-PARTY-LICENSES.md lists the components; NOTICE has the notices their licences ask for.",
             "This file was generated at build time by packaging/licenses.py from what the build contains."]
    lines += section("1. Runtime", list(extra))
    lines += section("2. Python packages in the server (%d)" % len(py_entries), py_entries)
    lines += section("3. Rust crates in the desktop app (%d)" % len(rust_entries), rust_entries)
    return "\n".join(lines).rstrip() + "\n"


def write(out, bundled_paths, cargo_dir=TAURI):
    """Write the whole file; returns {"python": n, "rust": n, "missing": [component without a licence file]}."""
    py = [python_entry(d) for d in bundled_distributions(bundled_paths)]
    rust = [rust_entry(c) for c in rust_crates(cargo_dir)]
    runtime = [cpython_entry(),
               ("Microsoft Visual C++ runtime (vcruntime140.dll, msvcp140.dll; Windows only)",
                "Redistributed unmodified under the Microsoft Visual Studio redistributable terms.", True),
               ("PyInstaller bootloader",
                "GPL-2.0-or-later with the PyInstaller bootloader exception, which allows bundling a program under "
                "any licence: https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt", True)]
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(render(py, rust, runtime), encoding="utf-8", newline="\n")
    missing = [h for h, _, own in py + rust + runtime if not own]
    return {"python": len(py), "rust": len(rust), "missing": missing}


def main(argv):
    if len(argv) == 2 and argv[0] == "--rust-only":
        rust = [rust_entry(c) for c in rust_crates()]
        Path(argv[1]).write_text(render([], rust), encoding="utf-8", newline="\n")
        missing = [h for h, _, own in rust if not own]
        print("%d crates, %d without a licence file of their own" % (len(rust), len(missing)))
        for h in missing:
            print("  " + h)
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
