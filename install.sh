#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Installs Statspad on macOS: downloads the newest .dmg from the GitHub release, checks its SHA-256 against the
# release's SHA256SUMS (an integrity check: the download is complete and uncorrupted; it doesn't prove who
# published it, because SHA256SUMS comes from the same place), and copies Statspad.app to /Applications (or ~/Applications). Linux, or a release without a
# .dmg for this Mac: `uv tool install` from the same release's source. See docs/install.md.
#
#   sh install.sh                  # newest release
#   sh install.sh --from-source    # uv instead of the app
#   sh install.sh --version X.Y.Z
#
# It never opens anything it didn't verify, and sends nothing but the downloads themselves.
set -eu
REPO="Bkapk/statspad"
FROM_SOURCE=0
VERSION=""
while [ $# -gt 0 ]; do
  case "$1" in
    --from-source) FROM_SOURCE=1 ;;
    --version) shift; VERSION="${1:-}" ;;
    *) echo "usage: install.sh [--from-source] [--version X.Y.Z]" >&2; exit 2 ;;
  esac
  shift
done

die() { echo "install.sh: $*" >&2; exit 1; }
get() { curl -fsSL --proto '=https' --tlsv1.2 -A statspad-install "$@"; }

if [ -n "$VERSION" ]; then
  echo "$VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$' || die "--version must be X.Y.Z"
  API="https://api.github.com/repos/$REPO/releases/tags/v$VERSION"
else
  API="https://api.github.com/repos/$REPO/releases/latest"
fi
RELEASE="$(get "$API")" || die "couldn't read the Statspad release from GitHub ($API)"
TAG="$(printf '%s' "$RELEASE" | grep -o '"tag_name": *"v[0-9]*\.[0-9]*\.[0-9]*"' | head -n 1 | sed 's/.*"\(v[^"]*\)"$/\1/')"
[ -n "$TAG" ] || die "the release has no vX.Y.Z tag"
VER="${TAG#v}"

from_source() {
  command -v uv >/dev/null 2>&1 || die "uv isn't installed. Install it (https://docs.astral.sh/uv/getting-started/installation/), then run this again with --from-source."
  echo "Installing Statspad $TAG from source with uv..."
  uv tool install --force --python 3.11 "git+https://github.com/$REPO@$TAG"
  echo "Done. Run: statspad setup"
}

if [ "$FROM_SOURCE" = 1 ] || [ "$(uname -s)" != "Darwin" ]; then
  from_source
  exit 0
fi

case "$(uname -m)" in
  arm64) ARCH="aarch64" ;;
  x86_64) echo "This is an Intel Mac: the Mac app is Apple silicon only. Installing from source instead."
          from_source
          exit 0 ;;
  *) ARCH="$(uname -m)" ;;
esac
DMG="Statspad-$VER-$ARCH.dmg"
asset_url() {
  want="https://github.com/$REPO/releases/download/$TAG/$1"
  printf '%s' "$RELEASE" | grep -o '"browser_download_url": *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/' | grep -Fx "$want" | head -n 1
}
DMG_URL="$(asset_url "$DMG")"
SUMS_URL="$(asset_url SHA256SUMS)"
if [ -z "$DMG_URL" ] || [ -z "$SUMS_URL" ]; then
  echo "The release $TAG has no $DMG (or no SHA256SUMS): installing from source instead."
  from_source
  exit 0
fi

TMP="$(mktemp -d)"
MNT=""
cleanup() { [ -n "$MNT" ] && hdiutil detach -quiet "$MNT" 2>/dev/null; rm -rf "$TMP"; }
trap cleanup EXIT INT TERM
echo "Downloading $DMG..."
get -o "$TMP/$DMG" "$DMG_URL"
get -o "$TMP/SHA256SUMS" "$SUMS_URL"
WANT="$(grep -E "^[0-9a-f]{64} [ *]$DMG\$" "$TMP/SHA256SUMS" | head -n 1 | cut -c1-64)"
[ -n "$WANT" ] || die "SHA256SUMS doesn't list $DMG: not opening it."
GOT="$(shasum -a 256 "$TMP/$DMG" | cut -c1-64)"
[ "$GOT" = "$WANT" ] || die "$DMG doesn't match SHA256SUMS (got $GOT, expected $WANT): not opening it."
echo "SHA-256 OK ($GOT)."

MNT="$TMP/mnt"
mkdir "$MNT"
hdiutil attach -quiet -nobrowse -readonly -mountpoint "$MNT" "$TMP/$DMG"
DEST="/Applications"
[ -w "$DEST" ] || { DEST="$HOME/Applications"; mkdir -p "$DEST"; }
osascript -e 'tell application "Statspad" to quit' >/dev/null 2>&1 || true
rm -rf "$DEST/Statspad.app"
cp -R "$MNT/Statspad.app" "$DEST/"
echo "Statspad $VER is in $DEST. It isn't notarized yet: the first time, Control-click it, choose Open, then Open"
echo "(or System Settings > Privacy & Security > Open Anyway). See docs/install.md."
