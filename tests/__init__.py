# SPDX-License-Identifier: AGPL-3.0-or-later
import atexit
import os
import shutil
import tempfile

# Tests never write to the OS keychain (secrets go to a file in each test's temp data folder), and anything that
# falls back to "the data folder" lands in a temp folder, never in the real %APPDATA%\Statspad. That folder goes
# when the run ends.
os.environ["STATSPAD_KEYRING"] = "off"
os.environ["STATSPAD_DATA"] = tempfile.mkdtemp(prefix="statspad-tests-")
atexit.register(shutil.rmtree, os.environ["STATSPAD_DATA"], True)
# Hermetic: nothing from the caller's shell (a dev server's STATSPAD_PORT, FAKE_PC, NO_BROWSER...) leaks in.
for _k in [k for k in os.environ if k.startswith(("STATSPAD_", "DECK_")) and k not in ("STATSPAD_KEYRING", "STATSPAD_DATA")]:
    os.environ.pop(_k, None)
