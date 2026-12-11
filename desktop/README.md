# Statspad tray app

The installed Statspad is this small Tauri v2 app (`statspad-app`) plus the Python server, built with PyInstaller
and shipped next to it as a resource (`server/statspad.exe`). Users never run the server by hand; the `statspad`
command on the PATH is that same server program.

| File | What it does |
|---|---|
| `src-tauri/src/main.rs` | One copy per user (a second launch hands its arguments over), the tray menu, the command line (`--hidden`, `--start`, `--stop`, `--quit`, `--autostart on\|off\|status`) |
| `src-tauri/src/sidecar.rs` | Starts the server, restarts it if it exits (2 s, doubling up to 60 s), stops it by closing its stdin, then ends it if it doesn't exit; its output goes to `logs/statspad.log` in the data folder |
| `src-tauri/src/link.rs` | The loopback link to the server (`statspad/shell.py` is the other end): 127.0.0.1, random port, random token, passed in the server's environment |
| `src-tauri/src/updates.rs` | The Tauri updater: the only code that installs an update, after checking its minisign signature |
| `src-tauri/src/autostart.rs` | Start at sign-in: HKCU `Run` on Windows, a LaunchAgent on macOS |
| `src-tauri/nsis/hooks.nsh` | Installer additions: stop a running copy, PATH, the Start at sign-in question; the uninstaller's keep or delete data |
| `src-tauri/tauri.conf.json` | Bundle (NSIS per user, `.app`/`.dmg`), the updater's public key and endpoint |

## Build

Use `packaging/build.ps1` (Windows) or `packaging/build.sh` (macOS) from the repository root: they build the server
first (`dist/sidecar/`), which `tauri.conf.json` bundles. Details, signing and local update tests:
[docs/releasing.md](../docs/releasing.md).

## Check

```
cd desktop/src-tauri
cargo clippy --all-targets
cargo clippy --all-targets --features test-updates
cargo test
```

The `test-updates` feature is for local update tests only (a loopback `STATSPAD_UPDATE_URL`); never ship it.
