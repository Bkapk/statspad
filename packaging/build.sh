#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Builds the macOS app and .dmg: the server with PyInstaller (dist/sidecar/Statspad), then the tray app with Tauri,
# which bundles it -> desktop/src-tauri/target/release/bundle/{macos,dmg}, signed ad hoc (tauri.conf.json
# bundle.macOS). Apple silicon only. A release is built by the macOS row of .github/workflows/release.yml, not by
# this script (docs/releasing.md); this is the same build for a Mac at hand, such as for the Mac device test.
#
#   sh packaging/build.sh                 # unsigned for updates unless TAURI_SIGNING_PRIVATE_KEY is set
#   sh packaging/build.sh --sidecar-only  # only the server
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
VER="$(sed -n 's/^__version__ = "\([^"]*\)"/\1/p' statspad/__init__.py)"
CARGO="$(sed -n 's/^version = "\([^"]*\)"/\1/p' desktop/src-tauri/Cargo.toml | head -n 1)"
[ "$CARGO" = "${VER%.dev*}" ] || { echo "Cargo.toml says $CARGO, statspad says $VER" >&2; exit 1; }

uv sync --locked --group build
uv run --no-sync python -m PyInstaller --noconfirm --clean --log-level WARN \
  --distpath dist/sidecar --workpath packaging/build/pyi packaging/statspad.spec
test "$(dist/sidecar/Statspad/statspad version)" = "statspad $VER"
uv run --no-sync python tools/release_check.py --bundle dist/sidecar/Statspad   # licences in, no ASIO DLLs
echo "Built the server: dist/sidecar/Statspad ($VER)"
[ "${1:-}" = "--sidecar-only" ] && exit 0

cd desktop
[ -d node_modules/@tauri-apps/cli ] || npm ci --no-audit --no-fund
if [ -n "${TAURI_SIGNING_PRIVATE_KEY:-}" ]; then
  npx tauri build --bundles app,dmg --ci
else
  npx tauri build --bundles app,dmg --ci --config '{"bundle":{"createUpdaterArtifacts":false}}'
fi
ls -l src-tauri/target/release/bundle/dmg/
