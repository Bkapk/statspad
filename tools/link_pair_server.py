# SPDX-License-Identifier: AGPL-3.0-or-later
"""TEST ONLY: `statspad run` for tools/link_pair_check.js, with one guard turned off.

The real server refuses POST /pair/link from the PC itself (loopback or its own LAN addresses), so the PC's own
browser can't become a screen in one tap. The end-to-end check has to drive the screen from a headless
browser on this same PC, so here, and only here, that one check says "not this PC". Everything else (the token,
HMAC, single use, limiters, ask-first, the owner click) is the shipped code. Never part of the app or the installer.
"""
import sys

from statspad import access
from statspad.cli import main

access.link_from_pc = lambda req: False

sys.exit(main(["run"] + sys.argv[1:]))
