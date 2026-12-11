# SPDX-License-Identifier: AGPL-3.0-or-later
"""The release's notes: the CHANGELOG.md section of one version, for the GitHub release and latest.json.

    python tools/release_notes.py 0.1.0        prints the "## [0.1.0]" section's text; exit 1 when there is none

The release workflow (.github/workflows/release.yml) runs it; a tag without notes doesn't build."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def section(text, version):
    """The lines under "## [version]" up to the next "## [" heading, trimmed. None when the heading is missing or
    the section is empty."""
    head = re.compile(r"^## \[%s\](\s|$)" % re.escape(version))
    out, inside = [], False
    for line in text.splitlines():
        if line.startswith("## ["):
            if inside:
                break
            inside = bool(head.match(line))
            continue
        if inside:
            out.append(line.rstrip())
    body = "\n".join(out).strip()
    return body or None


def main(argv):
    if len(argv) != 1 or not re.match(r"^\d+\.\d+\.\d+$", argv[0]):
        print("usage: release_notes.py X.Y.Z", file=sys.stderr)
        return 2
    body = section((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), argv[0])
    if not body:
        print("CHANGELOG.md has no notes for %s" % argv[0], file=sys.stderr)
        return 1
    sys.stdout.write(body + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
