# Releasing Statspad

How to ship a release (or a fix) in about 10 minutes of your time, how to check it, how to roll it back, and how the
update key is kept. This page is for the maintainer.

## How updates reach people

- Every installed Statspad checks for updates **by itself**, on by default: about a minute after it starts, then every
  6 hours. It downloads a newer release in the background, verifies it, and the tray then says
  **Update ready, restart (X.Y.Z)**. Nothing restarts until the person clicks that (or *Update now* on the server's
  page). A failed check stays quiet and is tried again later (after 15 minutes, then less often, at most every 6 h).
- People can turn it off with the tray's *Check for updates automatically* tick (a switch on the server's Settings
  page is planned, not there yet). *Check for updates* in the tray always works.
- The check is one plain `GET` of
  `https://github.com/Bkapk/statspad/releases/latest/download/latest.json`, and then of the installer it names: no
  install ID, no query string, no extra headers, no telemetry.
- The app installs nothing unless the installer's minisign signature verifies against the public key built into the
  app, the signature was made for exactly the version `latest.json` announces (`requireSignedVersion`), and that
  version is newer than its own (semver). It never installs an older version.
- Right before it installs, it asks `latest.json` again: an update that is no longer offered never installs, a newer
  replacement installs instead, and when GitHub doesn't answer nothing installs (the download keeps waiting).
- `/releases/latest/` skips drafts and pre-releases. **Publishing the draft is the moment a release goes out.**
- Dev builds (`0.9.3-dev.3`) never check by themselves.

## What a release is

| File on the GitHub release | What it is |
|---|---|
| `Statspad-Setup-X.Y.Z.exe` | Windows installer (NSIS, per user, no admin). Bundles the tray app and the server. |
| `Statspad-Setup-X.Y.Z.exe.sig` | Its minisign signature, for the updater. |
| `Statspad-X.Y.Z-aarch64.dmg` | macOS app for Apple silicon (macOS 14 or newer): drag Statspad into Applications. `install.sh` downloads it. |
| `Statspad-X.Y.Z-aarch64.app.tar.gz` | The same `Statspad.app`, packed for the Mac updater (installed copies download this, not the `.dmg`). |
| `Statspad-X.Y.Z-aarch64.app.tar.gz.sig` | Its minisign signature, for the updater. |
| `latest.json` | What the updater reads: version, notes, and per platform the file's URL and signature (`windows-x86_64`: the `.exe`; `darwin-aarch64`: the `.app.tar.gz`). |
| `SHA256SUMS` | SHA-256 of every file above; `install.ps1` and `install.sh` check it. |

**Windows x64 and Apple silicon Macs.** There is no Intel Mac build (the server's Python packages would need a
second, x86_64 build of everything) and no Linux app. The Mac app needs macOS 14 (Sonoma) or newer: the server's
arm64 wheels of numpy and onnxruntime are built for it (`tauri.conf.json` `minimumSystemVersion`; a test checks it
against `uv.lock`). `tools/release_check.py` (`PLATFORMS`, `RUNNERS`, `KINDS`) refuses a workflow that doesn't
build both, builds on any other runner, or a `latest.json` that names another platform or the wrong kind of file
for one (the Windows `.exe` for a Mac, say).

**Until the Mac device test passes** (`docs/device-test-macos.md`, on the `.dmg` of the draft), leave the draft
unpublished: the workflow builds the Mac files now, but nobody gets them before you publish.

**Mac permissions after an update.** macOS keeps Accessibility, Automation (Apple Events), Microphone and keychain
"Always Allow" per code identity. Releases are signed with Statspad's **stable self-signed identity** (see *The Mac
signing identity*), so an update is the same app to macOS and the grants should stay. The first update from an ad hoc
build (0.9.1 or older) changes the identity once: people grant them one last time (say so in that release's notes).
The device test checks it (grant Accessibility, update through the updater, try Remote). A local build
(`packaging/build.sh`) is still ad hoc and loses them.

The installer also puts `LICENSE`, `NOTICE` and `THIRD-PARTY-LICENSES.md` in the app folder, and
`server\THIRD-PARTY-LICENSES-FULL.txt` (every licence text of what that build contains, generated at build time by
`packaging/licenses.py`). On a Mac the same files are in `Statspad.app/Contents/Resources/` and its `server/` folder.

## Versions

| Where | Between releases | At a release |
|---|---|---|
| `statspad/__init__.py` | `__version__ = "0.9.3.dev0"` | `__version__ = "0.9.3"` |
| `desktop/src-tauri/Cargo.toml` | `version = "0.9.3"` | `version = "0.9.3"` |
| A local build's file name and About | `0.9.3-dev.N` (`build.ps1 -Dev N`) | `0.9.3` |

Versions compare as semver: `0.9.0-dev.2 < 0.9.0-dev.3 < 0.9.0 < 0.9.1-dev.1 < 0.9.1`. Releases are always plain
`X.Y.Z`; `tools/release_check.py` refuses anything else.

## Ship a fix in 10 minutes

You need: the fix merged on `main` with the checks green (`CONTRIBUTING.md`), and the one-time setup below done.

1. **Bump the version** (say the fix is 0.9.3):
   - `statspad/__init__.py`: `__version__ = "0.9.3"`
   - `desktop/src-tauri/Cargo.toml`: `version = "0.9.3"`, then in `desktop/src-tauri`: `cargo update -p statspad-app`
     (so `Cargo.lock` matches)
   - `CHANGELOG.md`: put the notes under `## [0.9.3] - YYYY-MM-DD`. That section becomes the release notes.
2. **Check it locally**: `python tools/release_check.py v0.9.3` must print nothing and exit 0, and
   `python tools/release_notes.py 0.9.3` must print the notes.
3. **Commit, tag, push** (this starts the release):

   ```
   git commit -am "Release 0.9.3"
   git tag v0.9.3
   git push origin main v0.9.3
   ```

4. **Approve the signing.** In GitHub, *Actions > Release*: the `check` and `build` jobs run by themselves (about 15
   minutes, without any key), then the `mac-sign` job waits for the `mac-sign` environment (and `sign` for the
   `release` environment, if that has a required reviewer). Approve. A few minutes later there is a **draft** release `v0.9.3` with every file in the table above.
5. **Check the draft** (2 minutes):
   - the files are all there, `SHA256SUMS` lists each one, and the `sums` job printed
     `latest.json: 0.9.3, ... all from this release`;
   - optional but worth it for anything big: download `Statspad-Setup-0.9.3.exe` on a test PC (not the PC you use
     every day) and run through `docs/device-test.md`, section 1; on a Mac, `Statspad-0.9.3-aarch64.dmg` and
     `docs/device-test-macos.md` (required for the first release with the Mac app).
6. **Publish** the draft. Within 6 hours every installed copy that has the check on downloads it, and its tray says
   *Update ready, restart*. To see what the apps see:

   ```
   curl -sL https://github.com/Bkapk/statspad/releases/latest/download/latest.json
   ```

7. **Back to dev**: `__version__ = "0.9.4.dev0"` and Cargo.toml `version = "0.9.4"` (plus `cargo update -p
   statspad-app`), a fresh `## [0.9.4] - Unreleased` heading in `CHANGELOG.md`, commit.

If the workflow fails, nothing was published: fix the cause, delete the tag (`git push origin :v0.9.3`,
`git tag -d v0.9.3`) and the draft if one was made, and tag again.

## Rolling back

The updater never installs an older version, so a rollback is "stop it spreading" plus "ship a newer good version".

1. **Stop it spreading (1 minute):** turn the bad release back into a draft, `gh release edit v0.9.3 --draft=true`
   (or delete the release on its GitHub page; keep the tag). `/releases/latest/` then points at the previous release
   again. Apps that haven't downloaded the bad version won't. Apps that downloaded it but didn't restart yet drop the
   download at their next check, and a click on *Update ready, restart* (or *Update now*) asks `latest.json` first:
   the bad version never starts, the tray goes back to *Check for updates*, or, once the fix is out, the fix
   installs instead. If GitHub doesn't answer at that moment, nothing installs.
2. **Fix the people who already installed it:** ship the next version (say 0.9.4) with the fix or with the bad change
   reverted, as above. Installed copies update to it as usual.
3. Never re-use a version number: 0.9.3 stays bad forever; the fix is 0.9.4.

Keep at least one good published release at all times: `/releases/latest/` must have something to point at.

## One-time setup

### The release key

Every installed app trusts one minisign public key (`plugins.updater.pubkey` in `desktop/src-tauri/tauri.conf.json`).
Until the release key exists, that is a **TEST key** for local tests, and `tools/release_check.py` refuses to release
with it.

1. On your own PC, in the repo:

   ```
   powershell -ExecutionPolicy Bypass -File packaging\new-release-key.ps1 -Generate
   ```

   It makes the key pair with a long random password, keeps the private key and the password in Windows Credential
   Manager (generic credentials `Statspad-release/updater-private-key` and `Statspad-release/updater-key-password`),
   writes the public key into `tauri.conf.json`, and deletes the temporary key files. It never shows either secret,
   refuses to run if the entries already exist, and refuses to replace a release key `tauri.conf.json` already
   trusts unless you add `-Force`. Commit the changed `tauri.conf.json`.

   The password is on the key generator's command line for about a second (Tauri's generator takes it no other
   way). Run `-Generate` where command-line auditing and EDR logging are off, or treat the password as logged.
2. **Make the one backup** (an encrypted copy, kept away from this PC). Create an entry in your password manager
   called "Statspad release update key", then:

   ```
   powershell -ExecutionPolicy Bypass -File packaging\new-release-key.ps1 -Copy key
   powershell -ExecutionPolicy Bypass -File packaging\new-release-key.ps1 -Copy password
   ```

   Each one puts one secret on the clipboard for 45 seconds: paste the key into the entry's notes and the password
   into its password field. The copy is marked to stay out of clipboard history and cloud clipboard sync; still,
   press Win+V afterwards and, if either secret shows there, delete it (or *Settings > System > Clipboard > Clear*).
   (Or, instead of a password manager: a USB stick encrypted with BitLocker To Go, a text
   file on it with both.) Keep exactly one backup; don't email it, don't put it in a cloud drive in plain text, and
   never commit it (`.gitignore` refuses `*.key` and similar).
3. Check: `packaging\new-release-key.ps1 -Status` says both entries are stored and which key the app trusts.

If the key is **lost** (no Credential Manager entry and no backup), installed copies can't be updated any more: make
a new key, and people install the next version by hand (say so on the release page and the README). If it
**leaks**, someone could sign an update. At once:

1. In the `release` environment, delete both secrets (`TAURI_SIGNING_PRIVATE_KEY`,
   `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`).
2. Check how it got out: your GitHub account (*Settings > Security log*, sessions, personal access tokens, SSH keys,
   authorised apps) and the logs of recent *Actions* runs, the `sign` job above all.
3. Make the new key: check that the backup holds the old one, delete the two Credential Manager entries by hand, then
   `new-release-key.ps1 -Generate -Force`.
4. Ship one release whose only change is the new public key, signed with the **old** key (installed copies trust
   only that one): for that one run, put the old key and password from the backup back in the environment by hand
   (*Settings > Environments > release*), and clear Win+V afterwards.
5. Then replace both environment secrets with the new key (`-SetGitHubSecrets`) and use only the new key.

### GitHub

Do all of this on the repository before the first tag is pushed. Nothing here is in the repository's files: a
fresh repository has no environments and no rulesets, and until they exist `sign` and `mac-sign` run without anyone
approving them.

1. *Settings > Environments > New environment* `release`. Tick *Required reviewers* and add yourself (tick
   *Prevent self-review* only if someone else can approve), and under *Deployment branches and tags* choose
   *Selected branches and tags* and add one rule of type **Tag** with the name pattern `v*` (no branch rule). Only
   the `sign` job uses this environment, so nothing else ever sees the key. When GitHub asks you to
   approve a `release` deployment, approve it only if the waiting job is exactly *Sign for the updater and draft the
   release*, in the *Release* workflow, for the tag you just pushed; reject anything else.
2. *Settings > Rules > Rulesets > New tag ruleset*: target tags `v*`, enforcement *Active*, tick *Restrict
   creations*, *Restrict updates* and *Restrict deletions*, and put only yourself (or *Repository admin*) in the
   bypass list. Then nobody else can make a tag the `release` environment accepts.
   Check it: *Settings > Rules > Rulesets* lists the ruleset as *Active* and targeting `v*`.
3. *Settings > Environments > New environment* `mac-sign`, set up the same way as `release` (required reviewer,
   deployment tags `v*` only). It holds `MAC_SIGN_CERT` and `MAC_SIGN_CERT_PASSWORD` (see *The Mac signing
   identity*), set from your own PC through stdin, never in the repo-wide secrets.
4. Put the two update-key secrets in that environment (not in the repo-wide secrets), from Credential Manager, through stdin:

   ```
   powershell -ExecutionPolicy Bypass -File packaging\new-release-key.ps1 -SetGitHubSecrets
   ```

   (needs `gh`, signed in as you). That sets `TAURI_SIGNING_PRIVATE_KEY` and `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`.
5. *Settings > Actions > General*: workflow permissions *Read repository contents*. The release workflow asks for
   write access only in the jobs that make the draft.

The build artifacts that `build` and `mac-sign` hand on are kept for 14 days (`retention-days`), so a run that waits
for approval longer than that has to be started again with a new tag push. `tauri build` runs with `-- --locked`
(cargo refuses to change `Cargo.lock`).

The workflow (`.github/workflows/release.yml`) pins every action to a commit SHA and runs five jobs:

| Job | Does | Has a signing key |
|---|---|---|
| `check` | the tag, versions, app identity, licences and key (`tools/release_check.py`) | no |
| `build` | per platform, on its own runner: the server (PyInstaller) and the app without an updater signature. Windows (`windows-latest`): the NSIS installer. macOS (`macos-15`, Apple silicon): `Statspad.app` signed ad hoc (`mac-sign` re-signs it), its `.dmg`, and the `.app.tar.gz` the updater installs. Each uploaded as a workflow artifact | no |
| `mac-sign` | after your approval, on `macos-15`: signs the app `build` made with the stable self-signed identity (`packaging/mac-sign.sh`), packs the `.dmg` and `.app.tar.gz` again. Builds nothing, can only read the repo | **the Mac certificate only** |
| `sign` | after `mac-sign`: signs the installer and the `.app.tar.gz` (`tauri signer sign`), writes `latest.json` (`tools/latest_json.py`), verifies it all (`release_check.py --latest`), makes the draft | **yes** |
| `sums` | checks `latest.json` against the draft again, signature included, and adds `SHA256SUMS` | no |

`sign` builds nothing: it installs only the pinned Tauri CLI (`npm ci --ignore-scripts`, so no package scripts run),
signs the files `build` made, and runs the repo's own small Python tools (standard library only). Only the signing
step gets the key, and nothing `build` installed or compiled can reach it. `tools/release_check.py` refuses a
workflow that breaks this: a key, any other secret but `GITHUB_TOKEN` (or the whole secrets context) or an
environment in any other job, or either signing job reading the other's; any trigger but a pushed `v*` tag; a `check` job that doesn't stop a tagged commit that isn't on `main`; in
`mac-sign` write permission, another runner, a build or install step, an action other than checkout,
download-artifact and upload-artifact, or no `if: always()` keychain cleanup; in `sign` a build step, an action other than checkout, setup-node and
download-artifact, `gh` other than `gh release create/upload/download` (no `gh api`, no curl or wget), or an
attached file other than the six in the table above but `SHA256SUMS` (named one by one, no `assets/*`); an action in
any job not pinned to a commit SHA; a build on a runner other than the listed Windows and Apple silicon ones
(`RUNNERS`: no Linux, no self-hosted, no Intel Mac), or a build that leaves out a platform; a cached toolchain; and
any other plain block-style `.yml`/`.yaml` workflow that names the `release` or `mac-sign` environment. These checks catch
mistakes; the real guard of the signing key is the `release` environment's tag rule and required reviewer. It reads the workflow line by line, not with a YAML parser, so the workflow must stay plain block-style YAML:
exactly the jobs `check`, `build`, `mac-sign`, `sign` and `sums`, plain keys, no flow style (`{...}`, or `[...]` in a job), no
anchors, aliases or tags. It refuses anything else rather than guess, and it reads text, not shell: a reviewer still
reads every change to the workflow. `release_check.py --latest`
also refuses an installer or archive larger than the app downloads (256 MB, `MAX_DOWNLOAD` in `updates.rs`). The
secrets are only ever passed as environment variables and never printed.

## The Android app's page (go.statspad.app)

The installable Android app is `web/index.html`, built by `tools/build_app.py` and served by GitHub Pages from the
`gh-pages` branch. It updates apart from the PC, so it must keep working with older Statspad versions: release the PC
side first, and don't remove a message or route the page of an installed app may still use.

1. `node tools/android_app_check.js` passes.
2. `python tools/build_app.py <empty folder>`, and make that folder the whole content of `gh-pages`. Nothing else
   belongs there: every page on go.statspad.app can read the screens' keys.
3. Open go.statspad.app on an Android device and check that an installed app still connects.

Installed apps and their pairings belong to this address. If the domain is ever lost, someone else's page could use
them: keep it on auto-renew, with two-factor sign-in at the registrar, Cloudflare and GitHub, and verify the domain
in GitHub's Pages settings so no other repository can claim it.

## Building by hand

Windows (needs uv, Rust, Node.js; Tauri downloads NSIS on the first build):

```
powershell -ExecutionPolicy Bypass -File packaging\build.ps1            # the checkout's version (0.9.3.dev0 -> 0.9.3-dev.0)
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -Dev 3     # 0.9.3-dev.3
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -Version 0.9.3
```

A version other than the checkout's is built from a temporary copy (the checkout never changes). The installer lands
in `dist\Statspad-Setup-<version>.exe` with a `.sha256`. Without a signing key there is no `.sig` or `latest.json`;
with one (`-KeyFile path` and `$env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD`) both are written to `dist\`. Every build
checks that the server folder has its licences and no PortAudio DLLs but the plain 64-bit one.

macOS, on an Apple silicon Mac (needs uv, Rust, Node.js and the Xcode command line tools, `xcode-select --install`):

```
sh packaging/build.sh                  # Statspad.app and Statspad_<version>_aarch64.dmg, signed ad hoc
sh packaging/build.sh --sidecar-only   # only the server
```

They land in `desktop/src-tauri/target/release/bundle/macos/` and `.../dmg/`. With `TAURI_SIGNING_PRIVATE_KEY` set,
Tauri also writes `Statspad.app.tar.gz` and its `.sig` for the updater. The release workflow names the files
`Statspad-<version>-aarch64.dmg` and `.app.tar.gz` instead.

## Testing an update locally (TEST key only)

The release build only ever talks to GitHub over https. A **test** build (`-TestUpdates`, the Cargo feature
`test-updates`) trusts the TEST key (`desktop/src-tauri/tests/fixtures/updater/TEST-pubkey.txt`) and also reads
`STATSPAD_UPDATE_URL`, but only if it points at `127.0.0.1` / `localhost`.

Without installing anything, `cargo test` in `desktop/src-tauri` already runs the updater end to end against a fake
GitHub on 127.0.0.1: a signed newer release is found, downloaded and verified with plain GETs only; a changed
installer, a signature from another key, a signature for another version and garbage are refused; an unreachable
server counts as offline.

A full install-and-update test needs a PC (or a Windows user account) where installing a test build is allowed:

```
$env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD = "<the TEST key's password>"
$k = "<a folder outside the repo>\TEST-tauri-updater.key"
packaging\build.ps1 -Dev 1 -TestUpdates -KeyFile $k -BaseUrl http://127.0.0.1:8899/a
# install dist\Statspad-Setup-0.9.3-dev.1.exe, pair a screen, change a setting; keep dist\ aside as a\
packaging\build.ps1 -Dev 2 -TestUpdates -KeyFile $k -BaseUrl http://127.0.0.1:8899/b
# serve the folders on 127.0.0.1:8899 (outside Statspad's 8790-8799), start the app with
# STATSPAD_UPDATE_URL=http://127.0.0.1:8899/b/latest.json: the tray says "Update ready, restart"; click it and
# check the screen is still paired and the setting kept
```

On a PC that also has the real Statspad installed, use **Statspad Dev** instead (`-DevIdentity`,
`packaging/dev-identity.json`): a separate app with its own identifier, install folder (`%LOCALAPPDATA%\Statspad
Dev`), data folder (`%APPDATA%\Statspad Dev`), port 8797 and no keychain. It never touches the real app's
autostart (it never starts at sign-in), `statspad` PATH entry, data or keychain entries, and never asks GitHub for
updates: it has no update address at all unless `STATSPAD_UPDATE_URL` names a loopback server. Its files have their
own names:

```
$env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD = "<the TEST key's password>"
$k = "<a folder outside the repo>\TEST-tauri-updater.key"
packaging\build.ps1 -Dev 1 -TestUpdates -DevIdentity -KeyFile $k -BaseUrl http://127.0.0.1:8899/a
# dist\Statspad-Dev-Setup-0.9.3-dev.1.exe (+ .sig, latest-dev.json): install it; move dist\ aside as <serve>\a\
packaging\build.ps1 -Dev 2 -TestUpdates -DevIdentity -KeyFile $k -BaseUrl http://127.0.0.1:8899/b
# move dist\ aside as <serve>\b\ (Statspad-Dev-Setup-0.9.3-dev.2.exe, its .sig, latest-dev.json), then serve it:
python -m http.server 8899 --bind 127.0.0.1 --directory <serve>
# quit Statspad Dev from its tray (a second start only hands over to the running copy), then start it with the
# address of the new feed:
$env:STATSPAD_UPDATE_URL = "http://127.0.0.1:8899/b/latest-dev.json"
& "$env:LOCALAPPDATA\Statspad Dev\statspad-dev-app.exe"
# about a minute later (or at once with the tray's Check for updates) the tray says "Update ready, restart";
# click it and check the screen is still paired and the setting kept
```

Uninstall it from *Settings > Apps* like any app.

Never publish a test build: it trusts the TEST key and accepts a loopback endpoint (the release check refuses both,
and the Statspad Dev identity).

## Code signing

The Windows installer is not code-signed yet. The Mac app has a **stable self-signed identity**: no Apple Developer
ID and no notarization, so macOS Gatekeeper still refuses the first open of the downloaded app until the person
allows it in *System Settings > Privacy & Security* (`docs/install.md` says how). Release notes say "stable
self-signed identity", never just "signed": it earns no trust from Apple. The minisign update signature is separate
from code signing and is always on.

### The Mac signing identity

One self-signed code-signing certificate ("Statspad Self-Signed", RSA 3072, valid until December 2036), made on the
maintainer's PC. macOS recognises the app by its identifier plus this certificate, so permissions should carry over from one update to the next.
`packaging/mac-sign-cert.sha1` holds its public SHA-1; the signing script refuses any other certificate.

- **Where it is:** the GitHub environment `mac-sign` (required reviewer, tags `v*` only), secrets `MAC_SIGN_CERT`
  (the `.p12`, base64) and `MAC_SIGN_CERT_PASSWORD`, plus one encrypted backup kept off GitHub by the maintainer.
- **What the job does** (`packaging/mac-sign.sh`): a temporary keychain with a random password, deleted even when
  signing fails; signs inside out (every Mach-O file, then the server, then the app, `--options runtime`, never
  `--deep`); verifies; checks the app's requirement names the certificate.
- The server gets `desktop/src-tauri/entitlements-server.plist`: a self-signed certificate has no Apple team ID, so
  the hardened runtime needs library validation off for the bundled Python to load its libraries.
- **Check a release:** `codesign -dr - /Applications/Statspad.app` shows the identifier
  `io.github.bkapk.statspad` and the certificate's hash, the same for every version.

**Rotation** (leaked, lost or expiring). A new certificate is a new identity: everyone grants the Mac permissions
once more. Updates themselves keep working (the updater trusts the minisign key, not this certificate).

1. If it leaked: delete both secrets in `mac-sign` first, then check your GitHub security log.
2. Make a new self-signed certificate with the *Code Signing* extended key usage, export it as a `.p12` with a long
   random password (macOS needs the 3DES/SHA-1 `.p12` format: `openssl pkcs12 -export -keypbe PBE-SHA1-3DES
   -certpbe PBE-SHA1-3DES -macalg sha1`), on your own PC, never in CI.
3. Set both secrets again through stdin (`gh secret set MAC_SIGN_CERT --env mac-sign`), put the new SHA-1 in
   `packaging/mac-sign-cert.sha1`, replace the backup, and say in the release notes that macOS asks again.

### Developer ID (planned, not built)

A Developer ID and notarization would also end the Gatekeeper warning. It needs an Apple Developer account (about
99 USD a year). The `mac-sign` job is the place for it: put the *Developer ID Application* `.p12` in its secrets,
sign with `--timestamp`, add notarization with an App Store Connect API key (`xcrun notarytool submit --wait`, then
`xcrun stapler staple` on the app and the `.dmg`), drop the library-validation entitlement, and extend
`tools/release_check.py` (the new secrets, in `mac-sign` only) in the same change. The first Developer ID update
changes the identity once more.
