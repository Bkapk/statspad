# SPDX-License-Identifier: AGPL-3.0-or-later
"""Builds the installable Android app's site (go.statspad.app): the dashboard page with a strict
Content-Security-Policy, its icons, manifest and service worker. docs/releasing.md says how to publish it.
Usage: python tools/build_app.py <new or empty folder>"""
import base64
import hashlib
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from statspad.access import APP_ORIGIN  # noqa: E402


def page(html):
    """The page holds the screen's key, so only its own script may run. http: and ws: because the PC can be at any
    private address; the page itself refuses others (CC.appAddr)."""
    blocks = re.findall(r"<script>(.*?)</script>", html, re.S)
    if len(blocks) != 1:
        raise SystemExit("index.html: expected one inline script, found %d" % len(blocks))
    sha = base64.b64encode(hashlib.sha256(blocks[0].encode()).digest()).decode()
    csp = ("default-src 'none'; script-src 'self' 'sha256-%s'; style-src 'unsafe-inline'; img-src 'self' blob:; "
           "media-src blob:; connect-src 'self' http: ws:; manifest-src 'self'; worker-src 'self'; base-uri 'none'; "
           "form-action 'none'" % sha)
    head = '<meta charset="utf-8">\n'
    if html.count(head) != 1:
        raise SystemExit("index.html: no charset line to put the policy after")
    return html.replace(head, head + '<meta http-equiv="Content-Security-Policy" content="%s">\n'
                        '<meta name="referrer" content="no-referrer">\n' % csp)


def build(out):
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise SystemExit("%s is not empty" % out)
    web = ROOT / "web"
    shutil.copytree(web / "icons", out / "icons", dirs_exist_ok=True)
    for name in ("grid.js", "sw.js", "manifest.webmanifest"):
        shutil.copy(web / name, out / name)
    html = (web / "index.html").read_bytes().decode("utf-8").replace("\r\n", "\n")
    (out / "index.html").write_bytes(page(html).encode("utf-8"))
    (out / "CNAME").write_bytes((APP_ORIGIN.split("//")[1] + "\n").encode())
    (out / ".nojekyll").write_bytes(b"")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    build(sys.argv[1])
    print("built", sys.argv[1])
