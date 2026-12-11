#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Signs the Mac app of a release with Statspad's stable self-signed identity, so macOS sees an update as the same app
# (its designated requirement, identifier plus certificate, stays the same). No Apple account, no notarization:
# Gatekeeper still asks before the first open. Run by the mac-sign job of .github/workflows/release.yml
# (docs/releasing.md, "The Mac signing identity"). It builds nothing.
#
#   sh packaging/mac-sign.sh import               MAC_SIGN_CERT (.p12, base64) and MAC_SIGN_CERT_PASSWORD into a
#                                                 temporary keychain
#   sh packaging/mac-sign.sh sign IN OUT VERSION  IN has build's Statspad-VERSION-aarch64.dmg and .app.tar.gz; OUT
#                                                 gets both again with the signed app
#   sh packaging/mac-sign.sh cleanup              deletes that keychain and restores the keychain search list
#
# The certificate must be the one in packaging/mac-sign-cert.sha1 (its SHA-1, public): another one would make macOS
# drop everyone's permissions, so it is refused. Nothing secret is printed or written into the checkout.
set -eu
umask 077
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
: "${RUNNER_TEMP:?runs on a GitHub macOS runner}"
KC="$RUNNER_TEMP/statspad-sign.keychain-db"
KC_LIST="$RUNNER_TEMP/statspad-sign.keychains"
EXPECT="$(tr -d ' \r\n' < "${MAC_SIGN_CERT_SHA1_FILE:-$ROOT/packaging/mac-sign-cert.sha1}" | tr 'a-f' 'A-F')"

fail() { echo "mac-sign: $*" >&2; exit 1; }

do_import() {
  [ -n "${MAC_SIGN_CERT:-}" ] || fail "MAC_SIGN_CERT isn't set in this environment (docs/releasing.md)"
  [ -n "${MAC_SIGN_CERT_PASSWORD:-}" ] || fail "MAC_SIGN_CERT_PASSWORD isn't set in this environment"
  p12="$RUNNER_TEMP/statspad-sign.p12"
  trap 'rm -f "$p12"' EXIT
  printf '%s' "$MAC_SIGN_CERT" | base64 --decode > "$p12"
  pass="$(openssl rand -hex 32)"                       # the temporary keychain's own password, gone with it
  security list-keychains -d user | sed -e 's/^ *"//' -e 's/"$//' > "$KC_LIST"
  security create-keychain -p "$pass" "$KC"
  security set-keychain-settings "$KC"                 # no lock timeout, no lock on sleep
  security unlock-keychain -p "$pass" "$KC"
  # -x: the private key can sign but can't be exported from the keychain again
  security import "$p12" -k "$KC" -x -f pkcs12 -P "$MAC_SIGN_CERT_PASSWORD" -T /usr/bin/codesign > /dev/null
  rm -f "$p12"
  security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$pass" "$KC" > /dev/null
  old_ifs="$IFS"; IFS='
'
  # shellcheck disable=SC2046
  security list-keychains -d user -s "$KC" $(cat "$KC_LIST")
  IFS="$old_ifs"
  security find-identity -p codesigning "$KC" | grep -q "$EXPECT" \
    || fail "the certificate isn't the one in packaging/mac-sign-cert.sha1 ($EXPECT)"
  echo "The signing certificate $EXPECT is in a temporary keychain."
}

sign_one() { codesign --force --timestamp=none --options runtime --sign "$EXPECT" --keychain "$KC" "$@"; }

do_sign() {
  in="$(cd "$1" && pwd)"; mkdir -p "$2"; out="$(cd "$2" && pwd)"; v="$3"
  tgz="$in/Statspad-$v-aarch64.app.tar.gz"; dmg="$in/Statspad-$v-aarch64.dmg"
  [ -f "$tgz" ] && [ -f "$dmg" ] || fail "build's artifact has no $tgz and $dmg"
  work="$RUNNER_TEMP/statspad-sign"
  mkdir -p "$work/app" "$work/mnt"
  tar -xzf "$tgz" -C "$work/app"
  app="$work/app/Statspad.app"
  server="$app/Contents/Resources/server/statspad"
  [ -f "$server" ] || fail "no server in the app"

  # inside out, never --deep: first every library and program inside, then the server, then the app
  find "$app/Contents" -type f ! -path "$server" ! -path "$app/Contents/MacOS/statspad-app" -print > "$work/files"
  n=0
  while IFS= read -r f; do
    case "$(file -b "$f")" in
      *Mach-O*) sign_one "$f"; n=$((n + 1)) ;;
    esac
  done < "$work/files"
  find "$app/Contents/Resources/server" -depth -type d -name '*.framework' -print > "$work/frameworks"
  while IFS= read -r f; do sign_one "$f"; done < "$work/frameworks"
  sign_one --identifier io.github.bkapk.statspad.server \
    --entitlements "$ROOT/desktop/src-tauri/entitlements-server.plist" "$server"
  sign_one --entitlements "$ROOT/desktop/src-tauri/entitlements.plist" "$app"
  echo "Signed $n libraries, the server and the app."

  codesign --verify --strict --verbose=2 "$server"
  codesign --verify --strict --verbose=2 "$app"
  codesign --verify --deep --strict "$app"             # checking only: every nested signature is whole
  req="$(codesign -dr - "$app" 2>/dev/null)"
  echo "$req"
  echo "$req" | tr 'a-f' 'A-F' | grep -q "$EXPECT" || fail "the app's requirement doesn't name the certificate"
  codesign -dr - "$server" 2>/dev/null

  # the updater archive, as build packs it
  COPYFILE_DISABLE=1 tar -czf "$out/Statspad-$v-aarch64.app.tar.gz" -C "$work/app" Statspad.app
  # the .dmg: the one build made (its window layout), with the signed app in place of the ad hoc one
  hdiutil convert "$dmg" -format UDRW -o "$work/rw.dmg" -quiet
  size="$(du -sm "$work/rw.dmg" | cut -f1)"
  hdiutil resize -size "$((size + 100))m" "$work/rw.dmg"
  hdiutil attach "$work/rw.dmg" -nobrowse -noautoopen -mountpoint "$work/mnt" -quiet
  rm -rf "$work/mnt/Statspad.app"
  ditto "$app" "$work/mnt/Statspad.app"
  codesign --verify --strict "$work/mnt/Statspad.app"
  hdiutil detach "$work/mnt" -quiet || { sleep 5; hdiutil detach "$work/mnt" -force -quiet; }
  hdiutil convert "$work/rw.dmg" -format UDZO -o "$out/Statspad-$v-aarch64.dmg" -quiet
  hdiutil verify -quiet "$out/Statspad-$v-aarch64.dmg"
  chmod 644 "$out"/*
  ls -l "$out"
}

# Restoring the search list and deleting the keychain are tried separately: one failing never skips the other.
do_cleanup() {
  bad=
  if [ -s "$KC_LIST" ]; then
    old_ifs="$IFS"; IFS='
'
    # shellcheck disable=SC2046
    security list-keychains -d user -s $(cat "$KC_LIST") || bad="the keychain search list wasn't restored."
    IFS="$old_ifs"
  fi
  if [ -f "$KC" ]; then
    security delete-keychain "$KC" || { bad="$bad delete-keychain failed."; rm -f "$KC" || true; }
  fi
  rm -f "$RUNNER_TEMP/statspad-sign.p12" "$KC_LIST"
  [ ! -e "$KC" ] || bad="$bad The temporary keychain is still there."
  [ -z "$bad" ] || fail "cleanup: $bad"
  echo "Temporary keychain deleted, search list restored."
}

case "${1:-}" in
  import) do_import ;;
  sign) [ $# -eq 4 ] || fail "sign IN OUT VERSION"; do_sign "$2" "$3" "$4" ;;
  cleanup) do_cleanup ;;
  *) fail "import | sign IN OUT VERSION | cleanup" ;;
esac
