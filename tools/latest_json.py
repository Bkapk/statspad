# SPDX-License-Identifier: AGPL-3.0-or-later
"""Write latest.json, the file every installed Statspad reads to find an update, next to the signed files: the
version, a link to the release notes, and one entry per platform (the file's download URL in this release and the
contents of its .sig file): the Windows installer (.exe) and the Mac updater archive (.app.tar.gz). The release
workflow's sign job runs it after `tauri signer sign`; packaging/build.ps1 writes the same shape for a local build.
Standard library only (the runner's python3).

    python3 tools/latest_json.py 0.9.0 https://github.com/OWNER/statspad windows-x86_64=assets/Statspad-Setup-0.9.0.exe darwin-aarch64=assets/Statspad-0.9.0-aarch64.app.tar.gz
"""
import json
import sys
import time
from pathlib import Path
from urllib.parse import quote

# the file each platform's updater installs: the NSIS installer on Windows, the packed .app on a Mac
KINDS = {"windows-x86_64": ".exe", "darwin-aarch64": ".app.tar.gz"}


def entry(version, base, file):
    file = Path(file)
    sig = Path(str(file) + ".sig").read_text(encoding="utf-8").strip()
    if not sig:
        raise ValueError("%s.sig is empty" % file)
    return {"signature": sig, "url": "%s/releases/download/v%s/%s" % (base, version, quote(file.name))}


def latest(version, repo_url, files, now=None):
    """files: {platform: its signed file}; the platforms in KINDS only, each with its kind of file."""
    base = repo_url.rstrip("/")
    platforms = {}
    for name, file in files.items():
        if name not in KINDS:
            raise ValueError("%s isn't a platform a release has (%s)" % (name, ", ".join(KINDS)))
        if not str(file).endswith(KINDS[name]):
            raise ValueError("%s needs a %s file, not %s" % (name, KINDS[name], Path(file).name))
        platforms[name] = entry(version, base, file)
    if not platforms:
        raise ValueError("no platform given")
    return {
        "version": version,
        "notes": "Statspad %s: %s/releases/tag/v%s" % (version, base, version),
        "pub_date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "platforms": platforms,
    }


def main(argv):
    pairs = [a.partition("=") for a in argv[2:]]
    if len(argv) < 3 or any(not sep for _, sep, _ in pairs):
        print(__doc__.strip().splitlines()[-1].strip(), file=sys.stderr)
        return 2
    files = {name: path for name, _, path in pairs}
    if len(files) != len(pairs):
        print("latest.json: a platform is named twice", file=sys.stderr)
        return 2
    try:
        data = latest(argv[0], argv[1], files)
    except (OSError, ValueError) as e:
        print("latest.json: %s" % e, file=sys.stderr)
        return 1
    out = Path(pairs[0][2]).parent / "latest.json"
    out.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print("wrote %s for %s (%s)" % (out, argv[0], ", ".join(files)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
