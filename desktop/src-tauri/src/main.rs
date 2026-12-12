//! Statspad's tray app (Windows notification area, macOS menu bar): a small Rust shell around the Python server.
//!
//! It starts the server (`server/statspad run`, the PyInstaller build bundled next to it), watches it and stops it
//! cleanly on Quit, at sign-out and before an update (sidecar.rs). It shows the app window (the server's /app page:
//! Overview, Devices, Pair, Health, Settings, About), opened from the Start menu, a tray click or a second launch;
//! closing it only hides it. Its menu also opens setup in the browser, starts and stops the
//! server, turns "Start at sign-in" on and off (autostart.rs), and keeps Statspad up to date (updates.rs): it checks
//! at start and every 6 hours unless the person turned that off, downloads and verifies a newer release in the
//! background and offers "Update ready, restart". It never restarts by itself.
//! One copy per user: a second launch hands its arguments to the first.
//!
//! The window is trusted by the owner token the server sends in its hello (over the tray link), never by being on
//! loopback alone: the window opens /app#owner=<token>, and the page trades it for a session (statspad/app_window.py).
//! The window is a plain remote page: no capability grants it any Tauri command (there is no capabilities folder).
//!
//! Command line (the Start menu entry and autostart use the first two):
//!   statspad-app                 start, and open the app window (if it already runs: show it)
//!   statspad-app --hidden        start without opening anything (sign-in)
//!   statspad-app --open app|setup|pair   (app and pair: the window; setup: the browser; `dashboard`, from older
//!                                          shortcuts, is the window too: the PC never opens the screens' page)
//!   statspad-app --start | --stop   start or stop the server (the tray stays)
//!   statspad-app --quit          stop the server and the tray app (the installer and uninstaller use it)
//!   statspad-app --autostart on|off|status   without the tray; exit code 0 = done / on, 1 = off, 2 = failed

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod autostart;
mod link;
mod sidecar;
mod updates;

use std::fs;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem};
use std::net::Ipv4Addr;
use tauri::tray::{MouseButton, MouseButtonState, TrayIcon, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder, WindowEvent, Wry};

use link::Reply;
use sidecar::{Event, Sidecar};

const STOP_GRACE: Duration = Duration::from_secs(10);
const EXIT_GRACE: Duration = Duration::from_secs(4); // sign-out: Windows waits only a few seconds
const RESTART_MARK: &str = "update-restart"; // in the data folder: the next start comes from an update
const WINDOW: &str = "main";
const WINDOW_SIZE: (f64, f64) = (960.0, 640.0);
const WINDOW_MIN: (f64, f64) = (720.0, 520.0);
/// How often the automatic check looks at its clock (and so how soon it notices being turned back on).
const UPDATE_TICK: Duration = Duration::from_secs(30);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Page {
    App,
    Setup,
    Pair,
}

impl Page {
    fn arg(self) -> &'static str {
        match self {
            Page::App => "app",
            Page::Setup => "setup",
            Page::Pair => "pair",
        }
    }

    /// The app window shows App and Pair (its Pair tab); the others open in the browser.
    fn view(self) -> Option<&'static str> {
        match self {
            Page::App => Some(""),
            Page::Pair => Some("pair"),
            _ => None,
        }
    }
}

/// The owner token from the server's hello: exactly 64 lowercase hex characters (secrets.token_hex(32)), else
/// nothing. It ends up in a URL fragment, so nothing else may get through.
fn owner_token(v: Option<&Value>) -> Option<String> {
    let t = v?.as_str()?;
    (t.len() == 64 && t.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))).then(|| t.to_string())
}

/// The address the window opens: this PC's server on loopback, the token in the fragment (never sent in a request;
/// the page trades it for a session and takes it out of the address), and the tab to show.
fn window_url(port: u16, owner: &str, view: &str) -> String {
    let mut u = format!("http://127.0.0.1:{port}/app#owner={owner}");
    if !view.is_empty() {
        u.push_str("&view=");
        u.push_str(view);
    }
    u
}

/// Where a link in the window may lead outside it (the About page's target=_blank links): Statspad's own pages on
/// GitHub, over https, and only in the default browser. Anything else asking for a new window gets nothing, so the
/// window never grows a bare WebView popup.
fn external_ok(u: &tauri::Url) -> bool {
    u.scheme() == "https"
        && u.host_str() == Some("github.com")
        && u.port().is_none()
        && u.username().is_empty()
        && u.password().is_none()
        && (u.path() == "/Bkapk/statspad" || u.path().starts_with("/Bkapk/statspad/"))
}

/// Open an external_ok() address in the default browser. The address goes as one argument, never through a shell.
fn open_external(u: &tauri::Url) -> std::io::Result<()> {
    #[cfg(windows)]
    let mut cmd = {
        let root = std::env::var_os("SystemRoot").unwrap_or_else(|| "C:\\Windows".into());
        let mut c = Command::new(PathBuf::from(root).join("System32").join("rundll32.exe"));
        c.arg("url.dll,FileProtocolHandler");
        c
    };
    #[cfg(target_os = "macos")]
    let mut cmd = Command::new("/usr/bin/open");
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut cmd = Command::new("xdg-open");
    let mut child = cmd.arg(u.as_str()).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn()?;
    thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(())
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Cmd {
    Default,
    Hidden,
    Start,
    Stop,
    Quit,
    Open(Page),
}

/// The arguments after the program name. Unknown ones are ignored (a plain launch).
fn parse(args: &[String]) -> Cmd {
    let mut it = args.iter().map(String::as_str);
    while let Some(a) = it.next() {
        match a {
            "--quit" => return Cmd::Quit,
            "--stop" => return Cmd::Stop,
            "--start" => return Cmd::Start,
            "--hidden" => return Cmd::Hidden,
            "--open" => {
                return match it.next() {
                    Some("pair") => Cmd::Open(Page::Pair),
                    // the screens' dashboard asks for a pairing code, which this PC must never get: the window
                    Some("app") | Some("dashboard") => Cmd::Open(Page::App),
                    _ => Cmd::Open(Page::Setup),
                }
            }
            _ => {}
        }
    }
    Cmd::Default
}

/// How long the update-restart marker counts: the installer restarts the app within a minute or two.
const RESTART_FRESH: Duration = Duration::from_secs(15 * 60);

/// Did an update start this process? True when the marker in the data folder names this app's version and was
/// written within RESTART_FRESH. The marker is removed either way, so it counts once.
fn from_update(data: &std::path::Path, version: &str) -> bool {
    let path = data.join(RESTART_MARK);
    let fresh = fs::metadata(&path).and_then(|m| m.modified()).ok()
        .and_then(|t| t.elapsed().ok())
        .is_some_and(|age| age < RESTART_FRESH);
    let named = fs::read_to_string(&path).is_ok_and(|v| v.trim() == version);
    let _ = fs::remove_file(&path);
    fresh && named
}

/// What this launch does. After an update the installer restarts the app with its old arguments plus `--hidden`
/// (updates::RESTART_ARG); an old `--open setup` would win in parse() and open the browser, so a valid restart
/// marker takes precedence over any opening argument: the app comes back quietly, as before the update.
fn launch_cmd(first: Cmd, after_update: bool) -> Cmd {
    match first {
        Cmd::Quit | Cmd::Stop => first,
        _ if after_update => Cmd::Hidden,
        _ => first,
    }
}

/// `--autostart on|off|status` runs on its own, without the tray: Some(exit code).
fn autostart_cli(args: &[String]) -> Option<i32> {
    let i = args.iter().position(|a| a == "--autostart")?;
    Some(match args.get(i + 1).map(String::as_str) {
        Some("on") => i32::from(autostart::set(true).is_err()) * 2,
        Some("off") => i32::from(autostart::set(false).is_err()) * 2,
        Some("status") => match autostart::get() {
            Ok(true) => 0,
            Ok(false) => 1,
            Err(_) => 2,
        },
        _ => 2,
    })
}

/// The data folder, the same rules as statspad/paths.py: STATSPAD_DATA (or DECK_DATA), else %APPDATA%\Statspad,
/// ~/Library/Application Support/Statspad, or ~/.config/statspad.
fn data_dir() -> PathBuf {
    for key in ["STATSPAD_DATA", "DECK_DATA"] {
        if let Some(v) = std::env::var_os(key).filter(|v| !v.is_empty()) {
            let p = PathBuf::from(v);
            return if p.is_absolute() { p } else { std::env::current_dir().unwrap_or_default().join(p) };
        }
    }
    data_base().join(if cfg!(target_os = "linux") { "statspad" } else { "Statspad" })
}

/// Where per-user app data lives on this OS: %APPDATA%, ~/Library/Application Support or ~/.config.
fn data_base() -> PathBuf {
    let home = || std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")).map(PathBuf::from).unwrap_or_default();
    if cfg!(windows) {
        std::env::var_os("APPDATA").map(PathBuf::from).unwrap_or_else(|| home().join("AppData").join("Roaming"))
    } else if cfg!(target_os = "macos") {
        home().join("Library").join("Application Support")
    } else {
        std::env::var_os("XDG_CONFIG_HOME").map(PathBuf::from).unwrap_or_else(|| home().join(".config"))
    }
}

/// The installed app's identifier (tools/release_check.py IDENTITY: the only one that can be released).
const RELEASE_ID: &str = "io.github.bkapk.statspad";
/// The fixed port of a local test identity: in the screens' 8790-8799 range, never 8790 (the installed app's).
const TEST_IDENTITY_PORT: &str = "8797";

/// A local test identity (packaging/dev-identity.json, "Statspad Dev": its own identifier, install folder and
/// single-instance lock) must not share anything with the installed Statspad on the same PC. Its server gets its own
/// data folder (named after the product), the fixed port 8797, and no OS keychain (its secrets stay in its own data
/// folder, so the "Statspad" Credential Manager entries are never read or written); autostart is off limits, in the
/// tray (autostart::forbid) and in the server (STATSPAD_NO_AUTOSTART). None for the real app: nothing changes.
fn test_identity_env(identifier: &str, product: &str, base: &std::path::Path) -> Option<Vec<(&'static str, String)>> {
    if identifier == RELEASE_ID {
        return None;
    }
    let product = if product.trim().is_empty() || product == "Statspad" { "Statspad Test" } else { product };
    Some(vec![
        ("STATSPAD_DATA", base.join(product).display().to_string()),
        ("STATSPAD_PORT", TEST_IDENTITY_PORT.to_string()),
        ("STATSPAD_KEYRING", "off".to_string()),
        // the server's autostart and `statspad start/stop` never fall back to the real app's "Statspad" task
        // (statspad/shell.py NoAutostart, statspad/cli.py task_op)
        ("STATSPAD_NO_AUTOSTART", "1".to_string()),
    ])
}

struct Tray {
    status: MenuItem<Wry>,
    toggle: MenuItem<Wry>,
    autostart: CheckMenuItem<Wry>,
    update: MenuItem<Wry>,
    auto_update: CheckMenuItem<Wry>,
    icon: Option<TrayIcon<Wry>>,
}

/// The tray's update line once a verified update waits for the restart ("Update ready, restart").
fn ready_text(version: &str) -> String {
    format!("Update ready, restart ({version})")
}

/// The tray's status line, also its tooltip: where the server really runs, from its hello. With the LAN address
/// a person can type it into a screen's Connection Doctor when the port is outside 8790-8799 (PORT-3).
fn status_text(wanted: bool, port: Option<u16>, address: Option<Ipv4Addr>) -> String {
    match (wanted, port, address) {
        (true, Some(p), Some(a)) => format!("Statspad is running at {a}:{p}"),
        (true, Some(p), None) => format!("Statspad is running (port {p})"),
        (true, None, _) => "Statspad is starting…".to_string(),
        (false, _, _) => "Statspad is stopped".to_string(),
    }
}

/// Who started an update round: the person (the tray's "Check for updates") or the automatic check.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Who {
    Person,
    Background,
}

/// The tray's update line after a round: its text and whether it can be clicked. Always enabled, so a click that
/// found another operation running never leaves it greyed out; the automatic check stays quiet about failures.
fn round_line(who: Who, r: &Result<updates::Outcome, updates::Failure>, ready: Option<&str>) -> (String, bool) {
    if let Some(v) = ready {
        return (ready_text(v), true); // a failed check keeps what is waiting; it is confirmed before it runs
    }
    let text = match (who, r) {
        (Who::Person, Ok(_)) => "Statspad is up to date (check again)",
        (Who::Person, Err(e)) => calm_line(e.kind).unwrap_or("Update check failed (try again)"),
        (Who::Background, _) => "Check for updates",
    };
    (text.to_string(), true)
}

/// The tray's words for a check that found no release ("none") or couldn't reach GitHub ("offline"): not errors.
fn calm_line(kind: &str) -> Option<&'static str> {
    match kind {
        "none" => Some("No update available right now (check again)"),
        "offline" => Some("Couldn't reach GitHub, will try again later"),
        _ => None,
    }
}

/// The tray's update line when an install didn't start (Engine::confirm said no).
fn confirm_line(e: &updates::Failure, ready: Option<&str>) -> (String, bool) {
    let text = match (e.kind, ready) {
        ("current", _) => "Statspad is up to date (check again)",
        (_, Some(_)) => "Couldn't confirm the update, not installed (try again)",
        (kind, None) => calm_line(kind).unwrap_or("Update check failed (try again)"),
    };
    (text.to_string(), true)
}

fn busy_reply() -> Reply {
    Reply::err(409, "busy", "an update is already running")
}

/// A tray change posted for `posted` (None: any) still applies when the sidecar is at generation `now`.
fn still_current(posted: Option<u64>, now: u64) -> bool {
    posted.map_or(true, |g| g == now)
}

struct Shell {
    app: AppHandle,
    sidecar: Sidecar,
    server_exe: PathBuf,
    data: PathBuf,
    port: Mutex<Option<u16>>,               // once the server said hello
    address: Mutex<Option<Ipv4Addr>>,       // its LAN address, from the same hello
    owner: Mutex<Option<String>>,           // its owner token, from the same hello: what the window signs in with
    pending_page: Mutex<Option<(Page, bool)>>, // a page asked for before the server was up
    upd: updates::Engine,                   // one update operation at a time, the verified installer, the last check
    next_check: Mutex<Instant>,             // when the automatic check runs next
    tray: Mutex<Option<Tray>>,
}

type Shared = Arc<Shell>;

impl Shell {
    /// Every change to the tray runs on the main thread, posted after the caller's locks are released: Tauri's menu
    /// setters wait for the main thread, and the main thread may be waiting for a lock (Start from the menu, or the
    /// app's exit stopping the server). So the tray mutex is only ever taken on the main thread, and nothing waits
    /// for the main thread while holding a lock (a Stop once deadlocked the tray this way).
    /// With `generation`, the change is dropped if the server was started or stopped since: a later one follows.
    fn with_tray(&self, generation: Option<u64>, f: impl FnOnce(&Tray) + Send + 'static) {
        let app = self.app.clone();
        let _ = self.app.run_on_main_thread(move || {
            let Some(s) = app.try_state::<Shared>() else { return };
            if !still_current(generation, s.sidecar.generation()) {
                return;
            }
            let tray = s.tray.lock().unwrap();
            if let Some(t) = tray.as_ref() {
                f(t);
            }
        });
    }

    fn show_state(&self) {
        let generation = self.sidecar.generation();
        let port = *self.port.lock().unwrap();
        let address = *self.address.lock().unwrap();
        let wanted = self.sidecar.wanted();
        let text = status_text(wanted, port, address);
        self.with_tray(Some(generation), move |t| {
            let _ = t.status.set_text(&text);
            let _ = t.toggle.set_text(if wanted { "Stop server" } else { "Start server" });
            if let Some(icon) = &t.icon {
                let _ = icon.set_tooltip(Some(&text));
            }
        });
    }

    fn on_sidecar(&self, e: Event, generation: u64) {
        if generation != self.sidecar.generation() {
            return; // from an earlier child (e.g. the Stopped of a server a later Start replaced): never clear its port
        }
        if e != Event::Started {
            *self.port.lock().unwrap() = None;
            *self.address.lock().unwrap() = None;
            *self.owner.lock().unwrap() = None;
        }
        if e == Event::Exited {
            let text = "Statspad stopped unexpectedly; starting it again…";
            self.with_tray(Some(generation), move |t| {
                let _ = t.status.set_text(text);
                if let Some(icon) = &t.icon {
                    let _ = icon.set_tooltip(Some(text));
                }
            });
            return;
        }
        self.show_state();
    }

    fn start_server(&self) {
        self.sidecar.start();
        self.show_state();
    }

    fn stop_server(&self) {
        self.sidecar.stop(STOP_GRACE);
        self.show_state();
    }

    /// Open a page: App and Pair in the app window, the others in this PC's browser through `server/statspad page
    /// ...` (a one-time setup link, so the page signs in by itself). Before the server is up, the page waits for
    /// its hello.
    fn open_page(self: &Shared, page: Page, running: bool) {
        let ready = self.port.lock().unwrap().is_some();
        if !ready {
            *self.pending_page.lock().unwrap() = Some((page, running));
            if !self.sidecar.wanted() {
                self.start_server();
            }
            return;
        }
        self.go(page, running);
    }

    fn go(self: &Shared, page: Page, running: bool) {
        match page.view() {
            Some(view) => self.show_window(view, false),
            None => {
                let me = self.clone();
                thread::spawn(move || me.run_page(page, running));
            }
        }
    }

    /// The window's address now, or None before the hello (port and owner token).
    fn window_target(&self, view: &str) -> Option<tauri::Url> {
        let port = (*self.port.lock().unwrap())?;
        let owner = self.owner.lock().unwrap().clone()?;
        window_url(port, &owner, view).parse().ok()
    }

    /// Show the app window (made on first use), at `view`. `reload`: a new server answered (a new port or token),
    /// so the window loads again even when hidden; its old session belonged to the server that stopped.
    fn show_window(&self, view: &str, reload: bool) {
        let Some(url) = self.window_target(view) else {
            self.sidecar.note("the app window waits for the server (no owner token yet)");
            return;
        };
        let app = self.app.clone();
        let view = view.to_string();
        let _ = self.app.run_on_main_thread(move || {
            if let Some(w) = app.get_webview_window(WINDOW) {
                if reload || !view.is_empty() || !w.is_visible().unwrap_or(false) {
                    let _ = w.navigate(url);
                }
                if !reload {
                    let _ = w.unminimize();
                    let _ = w.show();
                    let _ = w.set_focus();
                }
                return;
            }
            if reload {
                return; // no window yet: nothing to refresh
            }
            let (w, h) = WINDOW_SIZE;
            let (mw, mh) = WINDOW_MIN;
            let built = WebviewWindowBuilder::new(&app, WINDOW, WebviewUrl::External(url))
                .title("Statspad")
                .inner_size(w, h)
                .min_inner_size(mw, mh)
                .center()
                .focused(true)
                .on_new_window(|url, _features| {
                    if external_ok(&url) {
                        let _ = open_external(&url);
                    }
                    tauri::webview::NewWindowResponse::Deny // never a popup window of its own
                })
                .build();
            match built {
                Ok(win) => {
                    let me = win.clone();
                    win.on_window_event(move |e| {
                        if let WindowEvent::CloseRequested { api, .. } = e {
                            api.prevent_close(); // closing hides it: the tray and the server keep running
                            // a hidden page may keep running: its pairing view closes now (web/app.html)
                            let _ = me.eval("window.statspadHide && window.statspadHide()");
                            let _ = me.hide();
                        }
                    });
                }
                Err(e) => {
                    if let Some(s) = app.try_state::<Shared>() {
                        s.sidecar.note(&format!("couldn't open the app window: {e}"));
                    }
                }
            }
        });
    }

    fn run_page(&self, page: Page, running: bool) {
        let mut cmd = Command::new(&self.server_exe);
        cmd.arg("page").arg(page.arg());
        if running {
            cmd.arg("--running");
        }
        cmd.current_dir(&self.data).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        match cmd.output() {
            Ok(out) if out.status.success() => self.sidecar.note(&format!("opened the {} page", page.arg())),
            Ok(out) => {
                let mut why = String::from_utf8_lossy(&out.stdout).trim().to_string();
                why.push_str(String::from_utf8_lossy(&out.stderr).trim());
                self.sidecar.note(&format!("couldn't open the {} page: {}", page.arg(), why.chars().take(300).collect::<String>()));
            }
            Err(e) => self.sidecar.note(&format!("couldn't run {}: {e}", self.server_exe.display())),
        }
    }

    /// What a launch asks for: `first` for this process's own arguments, else a second launch's.
    fn command(self: &Shared, cmd: Cmd, first: bool) {
        match cmd {
            Cmd::Quit => {
                let me = self.clone();
                thread::spawn(move || me.quit());
            }
            Cmd::Stop => {
                let me = self.clone();
                thread::spawn(move || me.stop_server());
            }
            Cmd::Start | Cmd::Hidden => self.start_server(),
            Cmd::Open(p) => {
                self.start_server();
                self.open_page(p, false);
            }
            Cmd::Default => {
                let running = !first && self.sidecar.wanted();
                self.start_server();
                self.open_page(Page::App, running);
            }
        }
    }

    fn quit(&self) {
        self.sidecar.note("quitting");
        self.sidecar.stop(STOP_GRACE);
        self.app.exit(0);
    }

    fn toggle_autostart(&self) {
        let now = autostart::get().unwrap_or(false);
        if let Err(e) = autostart::set(!now) {
            self.sidecar.note(&format!("couldn't change Start at sign-in: {e}"));
        }
        let after = autostart::get().unwrap_or(now);
        self.with_tray(None, move |t| {
            let _ = t.autostart.set_checked(after);
        });
    }

    // ---------- updates ----------
    fn tray_update_text(&self, text: &str, enabled: bool) {
        let text = text.to_string();
        self.with_tray(None, move |t| {
            let _ = t.update.set_text(&text);
            let _ = t.update.set_enabled(enabled);
        });
    }

    /// One update round (Engine::round), with the log lines and the tray's update line it leaves.
    fn round(&self, busy: &updates::Busy, who: Who) -> Result<updates::Outcome, updates::Failure> {
        let before = self.upd.ready_version();
        let r = self.upd.round(busy, &self.app);
        match &r {
            Ok(o) => {
                if let Some(v) = &o.dropped {
                    self.sidecar.note(&format!("the update {v} that was ready is no longer offered; dropped it"));
                }
                if let Some(v) = o.ready.as_ref().filter(|v| before.as_ref() != Some(*v)) {
                    self.sidecar.note(&format!("Statspad {v} downloaded and verified; it installs at the restart"));
                }
            }
            Err(e) => self.sidecar.note(&format!("update check failed: {}", e.msg)),
        }
        let (text, enabled) = round_line(who, &r, self.upd.ready_version().as_deref());
        self.tray_update_text(&text, enabled);
        r
    }

    /// The automatic check: FIRST_WAIT after the start, then every CHECK_EVERY; failures are logged quietly
    /// and tried again sooner (updates::retry_after); a round skipped for another operation soon (BUSY_RETRY).
    /// Turned off: it skips its turns until turned on again.
    fn auto_updates(self: &Shared) {
        let version = self.app.package_info().version.to_string();
        if !updates::checks_by_itself(&version, cfg!(feature = "test-updates")) {
            self.sidecar.note("dev build: no automatic update check (the tray's Check for updates still works)");
            return;
        }
        *self.next_check.lock().unwrap() = Instant::now() + updates::FIRST_WAIT;
        let mut failures = 0u32;
        loop {
            thread::sleep(UPDATE_TICK);
            if Instant::now() < *self.next_check.lock().unwrap() {
                continue;
            }
            let mut skipped = false;
            if updates::auto_on(&self.data) {
                match self.upd.begin() {
                    None => skipped = true, // the person's own check or an install: try again soon
                    Some(busy) => match self.round(&busy, Who::Background) {
                        Ok(_) => failures = 0,
                        Err(_) => failures = failures.saturating_add(1),
                    },
                }
            }
            *self.next_check.lock().unwrap() = Instant::now() + updates::wait_after(skipped, failures);
        }
    }

    /// Turn the automatic check on or off (the tray tick, or Settings through the link). Turned on, it runs soon.
    fn set_auto_updates(&self, on: bool) -> std::io::Result<()> {
        let r = updates::set_auto(&self.data, on);
        let now = updates::auto_on(&self.data);
        if r.is_ok() && now {
            *self.next_check.lock().unwrap() = Instant::now();
        }
        self.sidecar.note(&format!("automatic update check {}", if now { "on" } else { "off" }));
        self.with_tray(None, move |t| {
            let _ = t.auto_update.set_checked(now);
        });
        r
    }

    /// The tray's update line: "Check for updates", or "Update ready, restart (X.Y.Z)" once one waits. The operation
    /// is taken first: while another one runs (the automatic check, the server's request), the click changes nothing
    /// and that operation sets the line when it ends.
    fn tray_update(self: &Shared) {
        let me = self.clone();
        thread::spawn(move || {
            let Some(busy) = me.upd.begin() else { return };
            if me.upd.ready_version().is_some() {
                if let Err(e) = me.install_confirmed(busy) {
                    me.sidecar.note(&format!("update not installed: {}", e.msg));
                }
                return;
            }
            me.tray_update_text("Checking for updates…", false);
            let _ = me.round(&busy, Who::Person);
        });
    }

    /// Install what the release feed offers now (Engine::confirm): the waiting installer if it is still the one
    /// offered, else its replacement; nothing when the release was pulled or the feed doesn't answer. Returns only if
    /// nothing was installed (a successful install on Windows ends this process; on macOS the app restarts).
    fn install_confirmed(&self, busy: updates::Busy) -> Result<(), updates::Failure> {
        self.tray_update_text("Checking the update…", false);
        match self.upd.confirm(&busy, &self.app) {
            Ok((update, bytes)) => self.install(busy, update, bytes),
            Err(e) => {
                self.refused_install(&e);
                Err(e)
            }
        }
    }

    fn refused_install(&self, e: &updates::Failure) {
        self.sidecar.note(&format!("update not started: {}", e.msg));
        let (text, enabled) = confirm_line(e, self.upd.ready_version().as_deref());
        self.tray_update_text(&text, enabled);
    }

    fn install(&self, busy: updates::Busy, update: tauri_plugin_updater::Update, bytes: Vec<u8>) -> Result<(), updates::Failure> {
        self.sidecar.note(&format!("installing Statspad {} (confirmed with the release feed, verified)", update.version));
        self.tray_update_text(&format!("Installing Statspad {}…", update.version), false);
        let _ = fs::write(self.data.join(RESTART_MARK), &update.version);
        self.sidecar.stop(STOP_GRACE);
        match updates::install(&update, &bytes) {
            Ok(()) => self.app.restart(),
            Err(e) => {
                let _ = fs::remove_file(self.data.join(RESTART_MARK));
                let e = self.upd.record(e);
                let version = update.version.clone();
                let kept = self.upd.keep(update, &bytes).is_ok(); // still verified: the next click tries again
                drop(bytes);
                drop(busy);
                self.start_server();
                if kept {
                    self.tray_update_text(&ready_text(&version), true);
                } else {
                    self.tray_update_text("Update failed (try again)", true);
                }
                Err(e)
            }
        }
    }

    // ---------- the server's requests over the loopback link ----------
    fn handle(self: &Shared, method: &str, path: &str, body: Value) -> Reply {
        match (method, path) {
            ("POST", "/hello") => {
                let Some(port) = body.get("port").and_then(Value::as_u64).and_then(|p| u16::try_from(p).ok()) else {
                    return Reply::err(400, "bad_request", "port missing");
                };
                // only the server running now may set the port (not one that is still shutting down)
                let pid = body.get("pid").and_then(Value::as_u64);
                if pid.is_some() && pid != self.sidecar.pid().map(u64::from) {
                    return Reply::err(409, "stale", "not the server this app runs now");
                }
                *self.port.lock().unwrap() = Some(port);
                // shown as text only, and only a well-formed IPv4 address
                *self.address.lock().unwrap() = body.get("address").and_then(Value::as_str).and_then(|a| a.parse().ok());
                let owner = owner_token(body.get("owner"));
                let changed = *self.owner.lock().unwrap() != owner;
                *self.owner.lock().unwrap() = owner;
                self.show_state();
                let pending = self.pending_page.lock().unwrap().take();
                match pending {
                    Some((page, running)) => self.go(page, running),
                    None if changed => self.show_window("", true), // an open window signs in to the new server
                    None => {}
                }
                Reply::ok(json!({"ok": true}))
            }
            // what the tray knows, without asking GitHub: for the server's Settings, setup and the screens' banner
            ("GET", "/update/state") => {
                let version = self.app.package_info().version.to_string();
                let automatic = updates::checks_by_itself(&version, cfg!(feature = "test-updates"));
                Reply::ok(self.upd.state(&version, updates::auto_on(&self.data), automatic))
            }
            // a person's Check now in Settings or setup: recorded like every check (GET /update/state)
            ("GET", "/update/check") => {
                let Some(busy) = self.upd.begin() else { return busy_reply() };
                let r = self.upd.check(&busy, &self.app);
                drop(busy);
                match r {
                    Ok((Some(u), _)) => {
                        let ready = self.upd.ready_version().as_deref() == Some(u.version.as_str());
                        Reply::ok(json!({"version": u.version, "newer": true, "notes": u.body, "ready": ready}))
                    }
                    Ok((None, dropped)) => {
                        if dropped.is_some() {
                            self.tray_update_text("Check for updates", true);
                        }
                        Reply::ok(json!({"version": self.app.package_info().version.to_string(), "newer": false}))
                    }
                    // no release yet, or no network: an answer, not an error (the server shows it calmly)
                    Err(e) if e.kind == "none" || e.kind == "offline" => Reply::ok(json!(
                        {"version": self.app.package_info().version.to_string(), "newer": false, "state": e.kind})),
                    Err(e) => Reply::err(502, e.kind, e.msg),
                }
            }
            // a person's one-click update: confirmed with the release feed first, then the answer, then the install
            ("POST", "/update/install") => {
                let Some(busy) = self.upd.begin() else { return busy_reply() };
                self.tray_update_text("Checking the update…", false);
                match self.upd.confirm(&busy, &self.app) {
                    Ok((update, bytes)) => {
                        let version = update.version.clone();
                        let me = self.clone();
                        thread::spawn(move || {
                            thread::sleep(Duration::from_millis(500)); // let the answer reach the server first
                            if let Err(e) = me.install(busy, update, bytes) {
                                me.sidecar.note(&format!("update failed: {}", e.msg));
                            }
                        });
                        Reply::ok(json!({"version": version}))
                    }
                    Err(e) => {
                        drop(busy);
                        self.refused_install(&e);
                        let status = if e.kind == "current" { 409 } else { 502 };
                        Reply::err(status, e.kind, e.msg)
                    }
                }
            }
            // the automatic check's switch, for the server's Settings page (which only its owner can change)
            ("GET", "/update/auto") => Reply::ok(json!({"auto": updates::auto_on(&self.data)})),
            ("POST", "/update/auto") => match body.get("auto").and_then(Value::as_bool) {
                Some(on) => match self.set_auto_updates(on) {
                    Ok(()) => Reply::ok(json!({"auto": updates::auto_on(&self.data)})),
                    Err(e) => Reply::err(500, "not_saved", format!("couldn't save the choice: {e}")),
                },
                None => Reply::err(400, "bad_request", "auto must be true or false"),
            },
            _ => Reply::err(404, "not_found", "no such request"),
        }
    }
}

/// A left click (on release) on the tray icon opens the window.
fn tray_opens_window(event: &TrayIconEvent) -> bool {
    matches!(event, TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. })
}

fn build_tray(app: &AppHandle, shell: &Shared) -> tauri::Result<()> {
    let status = MenuItem::with_id(app, "status", "Statspad is starting…", false, None::<&str>)?;
    let open = MenuItem::with_id(app, "open", "Open Statspad", true, None::<&str>)?;
    let setup = MenuItem::with_id(app, "setup", "Open setup", true, None::<&str>)?;
    let pair = MenuItem::with_id(app, "pair", "Show pairing QR", true, None::<&str>)?;
    let toggle = MenuItem::with_id(app, "toggle", "Stop server", true, None::<&str>)?;
    let on = autostart::get().unwrap_or(false);
    let auto = CheckMenuItem::with_id(app, "autostart", "Start at sign-in", !autostart::forbidden(), on, None::<&str>)?;
    let update = MenuItem::with_id(app, "update", "Check for updates", true, None::<&str>)?;
    let auto_on = updates::auto_on(&shell.data);
    let auto_update =
        CheckMenuItem::with_id(app, "auto_update", "Check for updates automatically", true, auto_on, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Quit Statspad", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[
        &status,
        &PredefinedMenuItem::separator(app)?,
        &open,
        &setup,
        &pair,
        &PredefinedMenuItem::separator(app)?,
        &toggle,
        &auto,
        &update,
        &auto_update,
        &PredefinedMenuItem::separator(app)?,
        &quit,
    ])?;
    *shell.tray.lock().unwrap() = Some(Tray { status, toggle, autostart: auto, update, auto_update, icon: None });
    let s = shell.clone();
    let c = shell.clone();
    let mut tray = TrayIconBuilder::with_id("statspad")
        .tooltip("Statspad")
        .menu(&menu)
        .show_menu_on_left_click(false) // a left click opens the window; the menu is on the right button
        .on_tray_icon_event(move |_tray, event| {
            if tray_opens_window(&event) {
                c.open_page(Page::App, false);
            }
        })
        .on_menu_event(move |_app, event| match event.id().as_ref() {
            "open" => s.open_page(Page::App, false),
            "setup" => s.open_page(Page::Setup, false),
            "pair" => s.open_page(Page::Pair, false),
            "toggle" => {
                if s.sidecar.wanted() {
                    let me = s.clone();
                    thread::spawn(move || me.stop_server());
                } else {
                    s.start_server();
                }
            }
            "autostart" => s.toggle_autostart(),
            "update" => s.tray_update(),
            "auto_update" => {
                let me = s.clone();
                thread::spawn(move || {
                    let on = !updates::auto_on(&me.data);
                    if let Err(e) = me.set_auto_updates(on) {
                        me.sidecar.note(&format!("couldn't save the update choice: {e}"));
                    }
                });
            }
            "quit" => {
                let me = s.clone();
                thread::spawn(move || me.quit());
            }
            _ => {}
        });
    if cfg!(target_os = "macos") {
        // a template image: macOS uses only its alpha and draws it black or white to suit the menu bar
        tray = tray.icon(tauri::include_image!("icons/tray-mac.png")).icon_as_template(true);
    } else if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    let icon = tray.build(app)?;
    if let Some(t) = shell.tray.lock().unwrap().as_mut() {
        t.icon = Some(icon);
    }
    shell.show_state(); // the tooltip follows the status line from here on
    Ok(())
}

/// Write a last line to the log before the process exits, so a start that fails leaves a trace.
fn log_fatal(path: &std::path::Path, msg: &str) {
    eprintln!("{msg}");
    sidecar::Log::new(path.to_path_buf()).line(&format!("[app] {msg}"));
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    #[allow(unused_mut)]
    let mut context = tauri::generate_context!();
    // a local test identity: its own data, port and secrets before anything reads them (the server inherits them)
    let product = context.config().product_name.clone().unwrap_or_default();
    let test_identity = test_identity_env(&context.config().identifier, &product, &data_base());
    if let Some(env) = &test_identity {
        for (k, v) in env {
            std::env::set_var(k, v);
        }
        autostart::forbid();
    }
    if let Some(code) = autostart_cli(&args) {
        std::process::exit(code);
    }
    let first = parse(&args);
    #[cfg(feature = "test-updates")]
    let test_endpoint = updates::test_endpoint(&mut context);
    #[cfg(feature = "test-updates")]
    let local_updates = test_endpoint.is_some();
    #[cfg(not(feature = "test-updates"))]
    let local_updates = false;
    if test_identity.is_some() && !local_updates {
        updates::no_endpoints(&mut context); // never the real release: it would replace the installed Statspad
    }

    let app = tauri::Builder::default()
        // a second launch hands its arguments to this copy and exits
        .plugin(tauri_plugin_single_instance::init(|app, argv, _cwd| {
            let cmd = parse(argv.get(1..).unwrap_or(&[]));
            if let Some(shell) = app.try_state::<Shared>() {
                shell.inner().command(cmd, false);
            }
        }))
        .plugin(tauri_plugin_updater::Builder::new().build())
        .setup(move |app| {
            if matches!(first, Cmd::Quit | Cmd::Stop) {
                std::process::exit(0); // nothing runs: nothing to stop
            }
            #[cfg(target_os = "macos")]
            app.set_activation_policy(tauri::ActivationPolicy::Accessory);
            let handle = app.handle().clone();
            let data = data_dir();
            let exe = if cfg!(windows) { "statspad.exe" } else { "statspad" };
            let server_exe = app.path().resource_dir()?.join("server").join(exe);

            let h = handle.clone();
            let link = link::serve(Arc::new(move |m, p, b| match h.try_state::<Shared>() {
                Some(s) => s.inner().handle(m, p, b),
                None => Reply::err(503, "starting", "the app is starting"),
            }))?;
            let env = vec![
                ("STATSPAD_SHELL_URL".to_string(), link.url.clone()),
                ("STATSPAD_SHELL_TOKEN".to_string(), link.token.clone()),
                ("PYTHONUNBUFFERED".to_string(), "1".to_string()),
                ("PYTHONIOENCODING".to_string(), "utf-8".to_string()),
                ("STATSPAD_BACKGROUND".to_string(), "1".to_string()),
            ];
            let h = handle.clone();
            let on_event: sidecar::OnEvent = Arc::new(move |e, generation| {
                if let Some(s) = h.try_state::<Shared>() {
                    s.on_sidecar(e, generation);
                }
            });
            let log = data.join("logs").join("statspad.log");
            let sidecar = Sidecar::new(server_exe.clone(), data.clone(), env, log, on_event);
            let product = handle.config().product_name.clone().unwrap_or_else(|| "Statspad".into());
            let shell: Shared = Arc::new(Shell {
                app: handle.clone(),
                sidecar,
                server_exe,
                data: data.clone(),
                port: Mutex::new(None),
                address: Mutex::new(None),
                owner: Mutex::new(None),
                pending_page: Mutex::new(None),
                upd: updates::Engine::new(updates::cache_dir(&product)),
                next_check: Mutex::new(Instant::now() + updates::FIRST_WAIT),
                tray: Mutex::new(None),
            });
            app.manage(shell.clone());
            build_tray(&handle, &shell)?;
            shell.sidecar.note(&format!("Statspad app {} started", handle.package_info().version));
            if test_identity.is_some() {
                shell.sidecar.note(&format!("TEST IDENTITY {}: data {}, port {TEST_IDENTITY_PORT}, no keychain, \
                                             no autostart", handle.config().identifier, data.display()));
            }
            thread::spawn(move || updates::remove_old_downloads(&product));
            let me = shell.clone();
            thread::spawn(move || me.auto_updates());
            #[cfg(feature = "test-updates")]
            if let Some(url) = &test_endpoint {
                shell.sidecar.note(&format!("TEST BUILD: updates come from {url}"));
            }
            // started by the installer after an update: come back quietly, as before the update
            let version = handle.package_info().version.to_string();
            shell.command(launch_cmd(first, from_update(&data, &version)), true);
            Ok(())
        })
        .build(context)
        .unwrap_or_else(|e| {
            let log = data_dir().join("logs").join("statspad.log");
            log_fatal(&log, &format!("Statspad couldn't start its tray app: {e}"));
            std::process::exit(1)
        });

    app.run(|app, event| {
        if let RunEvent::Exit = event {
            // Quit, sign-out (WM_ENDSESSION) or the end of an update: the server goes first
            if let Some(s) = app.try_state::<Shared>() {
                s.sidecar.stop(EXIT_GRACE);
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_fatal_start_error_lands_in_the_log() {
        let dir = std::env::temp_dir().join(format!("statspad-fatal-{}", std::process::id()));
        let log = dir.join("logs").join("statspad.log");
        log_fatal(&log, "Statspad couldn't start its tray app: boom");
        let text = fs::read_to_string(&log).unwrap();
        assert!(text.contains("[app] Statspad couldn't start its tray app: boom"), "{text}");
        let _ = fs::remove_dir_all(&dir);
    }

    fn args(a: &[&str]) -> Vec<String> {
        a.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn a_tray_change_from_an_earlier_start_or_stop_is_dropped() {
        assert!(still_current(Some(4), 4));
        assert!(!still_current(Some(3), 4), "a Stop's paint delivered after a later Start");
        assert!(still_current(None, 9), "update and autostart lines don't depend on the server");
    }

    #[test]
    fn launches_mean_what_they_say() {
        assert_eq!(parse(&args(&[])), Cmd::Default);
        assert_eq!(parse(&args(&["--hidden"])), Cmd::Hidden);
        assert_eq!(parse(&args(&["--quit"])), Cmd::Quit);
        assert_eq!(parse(&args(&["--stop"])), Cmd::Stop);
        assert_eq!(parse(&args(&["--start"])), Cmd::Start);
        assert_eq!(parse(&args(&["--open", "pair"])), Cmd::Open(Page::Pair));
        assert_eq!(parse(&args(&["--open", "app"])), Cmd::Open(Page::App));
        assert_eq!(parse(&args(&["--open", "dashboard"])), Cmd::Open(Page::App)); // never the code prompt
        assert_eq!(parse(&args(&["--open"])), Cmd::Open(Page::Setup));
        assert_eq!(parse(&args(&["--open", "C:\\evil.exe"])), Cmd::Open(Page::Setup));
        assert_eq!(parse(&args(&["--something", "else"])), Cmd::Default);
    }

    #[test]
    fn after_an_update_the_app_comes_back_quietly() {
        // the installer restarts it with its old arguments, then updates::RESTART_ARG
        assert_eq!(parse(&args(&[updates::RESTART_ARG])), Cmd::Hidden);
        assert_eq!(parse(&args(&["--hidden", updates::RESTART_ARG])), Cmd::Hidden);
    }

    #[test]
    fn a_valid_restart_marker_beats_the_old_opening_argument() {
        // a bug found in review: `--open setup --hidden` parsed as Open(Setup) and opened the browser after an update
        let old = parse(&args(&["--open", "setup", updates::RESTART_ARG]));
        assert_eq!(old, Cmd::Open(Page::Setup));
        assert_eq!(launch_cmd(old, true), Cmd::Hidden);
        assert_eq!(launch_cmd(old, false), Cmd::Open(Page::Setup), "no marker: the argument still counts");
        for c in [Cmd::Default, Cmd::Start, Cmd::Hidden, Cmd::Open(Page::Pair)] {
            assert_eq!(launch_cmd(c, true), Cmd::Hidden);
        }
        assert_eq!(launch_cmd(Cmd::Quit, true), Cmd::Quit);

        let dir = std::env::temp_dir().join(format!("statspad-marker-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let mark = dir.join(RESTART_MARK);
        fs::write(&mark, "0.1.1").unwrap();
        assert!(from_update(&dir, "0.1.1"));
        assert!(!mark.exists(), "it counts once");
        assert!(!from_update(&dir, "0.1.1"), "no marker");
        fs::write(&mark, "0.1.0").unwrap();
        assert!(!from_update(&dir, "0.1.1"), "a marker for another version");
        assert!(!mark.exists());
        fs::write(&mark, "0.1.1").unwrap();
        let old_time = std::time::SystemTime::now() - Duration::from_secs(3600);
        fs::File::options().write(true).open(&mark).unwrap().set_modified(old_time).unwrap();
        assert!(!from_update(&dir, "0.1.1"), "a stale marker");
        assert!(!mark.exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_ready_update_says_so_in_the_chosen_words() {
        assert_eq!(ready_text("0.9.1"), "Update ready, restart (0.9.1)");
        assert!(ready_text("0.9.1").starts_with("Update ready, restart"));
    }

    fn fail(kind: &'static str) -> updates::Failure {
        updates::Failure { kind, msg: "x".into() }
    }

    #[test]
    fn the_update_line_is_never_left_greyed_out_after_a_round() {
        let ok: Result<updates::Outcome, updates::Failure> = Ok(updates::Outcome { ready: None, dropped: None });
        let failed: Result<updates::Outcome, updates::Failure> = Err(fail("offline"));
        // the person's click: says what happened
        assert_eq!(round_line(Who::Person, &ok, None), ("Statspad is up to date (check again)".into(), true));
        assert_eq!(round_line(Who::Person, &failed, None),
                   ("Couldn't reach GitHub, will try again later".into(), true));
        let none: Result<updates::Outcome, updates::Failure> = Err(fail("none"));
        let rejected: Result<updates::Outcome, updates::Failure> = Err(fail("rejected"));
        assert_eq!(round_line(Who::Person, &none, None), ("No update available right now (check again)".into(), true));
        assert_eq!(round_line(Who::Person, &rejected, None), ("Update check failed (try again)".into(), true));
        // the automatic check that found nothing or failed puts the plain line back (it may have overlapped a
        // click that set "Checking for updates…")
        for r in [&ok, &failed, &none, &rejected] {
            assert_eq!(round_line(Who::Background, r, None), ("Check for updates".into(), true));
        }
        // whatever the round, a verified update that waits stays offered
        for who in [Who::Person, Who::Background] {
            for r in [&ok, &failed, &none, &rejected] {
                assert_eq!(round_line(who, r, Some("0.9.1")), (ready_text("0.9.1"), true));
            }
        }
    }

    #[test]
    fn an_install_that_didnt_start_says_why_and_stays_clickable() {
        assert_eq!(confirm_line(&fail("current"), None), ("Statspad is up to date (check again)".into(), true));
        assert_eq!(confirm_line(&fail("offline"), Some("0.9.1")),
                   ("Couldn't confirm the update, not installed (try again)".into(), true));
        assert_eq!(confirm_line(&fail("rejected"), None), ("Update check failed (try again)".into(), true));
        assert_eq!(confirm_line(&fail("none"), None), ("No update available right now (check again)".into(), true));
        assert_eq!(confirm_line(&fail("offline"), None),
                   ("Couldn't reach GitHub, will try again later".into(), true));
        assert_eq!(confirm_line(&fail("none"), Some("0.9.1")),
                   ("Couldn't confirm the update, not installed (try again)".into(), true));
        let r = busy_reply();
        assert_eq!(r.status, 409);
    }

    #[test]
    fn a_click_during_another_update_operation_changes_nothing() {
        // tray_update takes the one-operation guard before it touches the menu: a click while the automatic check
        // (or an install) runs gets no guard and returns, so the line is the running operation's to set
        let e = updates::Engine::new(std::env::temp_dir().join(format!("statspad-click-{}", std::process::id())));
        let running = e.begin().expect("the automatic check");
        assert!(e.begin().is_none(), "the click");
        let src = include_str!("main.rs").replace("\r\n", "\n"); // a Windows checkout has CRLF
        let body = &src[src.find("fn tray_update(self: &Shared)").unwrap()..];
        let body = &body[..body.find("\n    }\n").unwrap()];
        assert!(body.find("upd.begin()").unwrap() < body.find("tray_update_text").unwrap());
        drop(running);
        assert!(e.begin().is_some());
    }

    #[test]
    fn the_status_and_tooltip_show_the_real_address() {
        let a: Ipv4Addr = "192.168.1.20".parse().unwrap();
        assert_eq!(status_text(true, Some(8791), Some(a)), "Statspad is running at 192.168.1.20:8791");
        assert_eq!(status_text(true, Some(51234), None), "Statspad is running (port 51234)");
        assert_eq!(status_text(true, None, Some(a)), "Statspad is starting…");
        assert_eq!(status_text(false, Some(8791), Some(a)), "Statspad is stopped");
    }

    #[test]
    fn the_owner_token_must_be_64_lowercase_hex() {
        let good = "0123456789abcdef".repeat(4);
        assert_eq!(owner_token(Some(&json!(good))), Some(good.clone()));
        assert_eq!(owner_token(None), None);
        assert_eq!(owner_token(Some(&json!(null))), None);
        assert_eq!(owner_token(Some(&json!(42))), None);
        assert_eq!(owner_token(Some(&json!(good.to_uppercase()))), None);
        assert_eq!(owner_token(Some(&json!(&good[..63]))), None);
        assert_eq!(owner_token(Some(&json!(format!("{good}0")))), None);
        let sneaky = format!("{}&view=x", &good[..56]);
        assert_eq!(owner_token(Some(&json!(sneaky))), None, "nothing but hex reaches the URL");
    }

    #[test]
    fn the_window_opens_the_app_page_on_loopback_with_the_token_in_the_fragment() {
        let t = "ab".repeat(32);
        let u = window_url(8791, &t, "");
        assert_eq!(u, format!("http://127.0.0.1:8791/app#owner={t}"));
        let parsed: tauri::Url = u.parse().unwrap();
        assert_eq!(parsed.host_str(), Some("127.0.0.1"));
        assert_eq!(parsed.path(), "/app");
        assert_eq!(parsed.query(), None, "the token is never in the query, so no request carries it");
        assert_eq!(window_url(51234, &t, "pair"), format!("http://127.0.0.1:51234/app#owner={t}&view=pair"));
    }

    #[test]
    fn only_statspads_own_pages_open_outside_the_window() {
        let ok = |s: &str| external_ok(&s.parse().unwrap());
        assert!(ok("https://github.com/Bkapk/statspad"));
        assert!(ok("https://github.com/Bkapk/statspad/issues"));
        for bad in [
            "http://github.com/Bkapk/statspad",
            "https://github.com/Bkapk/statspadx",
            "https://github.com/Bkapk/other",
            "https://github.com.evil.example/Bkapk/statspad",
            "https://user@github.com/Bkapk/statspad",
            "https://github.com:8443/Bkapk/statspad",
            "file:///C:/Windows/System32/calc.exe",
            "http://127.0.0.1:8790/app",
            "javascript:alert(1)",
        ] {
            assert!(!ok(bad), "{bad}");
        }
    }

    #[test]
    fn the_window_shows_app_and_pair_and_the_browser_the_rest() {
        assert_eq!(Page::App.view(), Some(""));
        assert_eq!(Page::Pair.view(), Some("pair"));
        assert_eq!(Page::Setup.view(), None);
        assert!(WINDOW_MIN.0 <= WINDOW_SIZE.0 && WINDOW_MIN.1 <= WINDOW_SIZE.1);
        assert_eq!(WINDOW_SIZE, (960.0, 640.0));
        assert_eq!(WINDOW_MIN, (720.0, 520.0));
    }

    #[test]
    fn a_left_click_on_the_tray_opens_the_window_and_nothing_else_does() {
        use tauri::tray::TrayIconId;
        use tauri::{PhysicalPosition, Rect};
        let click = |button, button_state| TrayIconEvent::Click {
            id: TrayIconId::new("statspad"),
            position: PhysicalPosition::new(0.0, 0.0),
            rect: Rect::default(),
            button,
            button_state,
        };
        assert!(tray_opens_window(&click(MouseButton::Left, MouseButtonState::Up)));
        assert!(!tray_opens_window(&click(MouseButton::Left, MouseButtonState::Down)), "once per click");
        assert!(!tray_opens_window(&click(MouseButton::Right, MouseButtonState::Up)), "the right button: the menu");
    }

    #[test]
    fn autostart_cli_only_takes_its_own_words() {
        assert_eq!(autostart_cli(&args(&["--hidden"])), None);
        assert_eq!(autostart_cli(&args(&["--autostart"])), Some(2));
        assert_eq!(autostart_cli(&args(&["--autostart", "maybe"])), Some(2));
    }

    #[test]
    fn a_test_identity_shares_nothing_with_the_installed_app() {
        let base = PathBuf::from("C:\\Users\\x\\AppData\\Roaming");
        assert_eq!(test_identity_env(RELEASE_ID, "Statspad", &base), None, "the real app: nothing changes");
        let env = test_identity_env("io.github.bkapk.statspad.dev", "Statspad Dev", &base).unwrap();
        let get = |k: &str| env.iter().find(|(n, _)| *n == k).map(|(_, v)| v.clone()).unwrap();
        assert_eq!(PathBuf::from(get("STATSPAD_DATA")), base.join("Statspad Dev"));
        assert_ne!(PathBuf::from(get("STATSPAD_DATA")), base.join("Statspad"), "never the installed app's data");
        assert_eq!(get("STATSPAD_PORT"), "8797");
        assert!(!["8765", "8790"].contains(&get("STATSPAD_PORT").as_str()));
        assert_eq!(get("STATSPAD_KEYRING"), "off", "never the \"Statspad\" Credential Manager entries");
        assert_eq!(get("STATSPAD_NO_AUTOSTART"), "1", "never the \"Statspad\" sign-in task");
        // a misconfigured identity that kept the real product name still gets a folder of its own
        let env = test_identity_env("io.github.bkapk.statspad.dev", "Statspad", &base).unwrap();
        assert_eq!(PathBuf::from(&env[0].1), base.join("Statspad Test"));
        assert_eq!(RELEASE_ID, serde_json::from_str::<Value>(include_str!("../tauri.conf.json")).unwrap()["identifier"]);
    }

    #[test]
    fn the_dev_identity_overlay_and_its_hooks_leave_the_real_install_alone() {
        let dev: Value = serde_json::from_str(include_str!("../../../packaging/dev-identity.json")).unwrap();
        let real: Value = serde_json::from_str(include_str!("../tauri.conf.json")).unwrap();
        for key in ["identifier", "productName", "mainBinaryName"] {
            assert!(dev[key].is_string() && dev[key] != real[key], "{key} must differ from the real app's");
        }
        // the server recognises a test build's tray program by this name too (statspad/shell.py TEST_APP_NAMES)
        assert!(include_str!("../../../statspad/shell.py")
            .contains(&format!("TEST_APP_NAMES = (\"{0}.exe\", \"{0}\")", dev["mainBinaryName"].as_str().unwrap())));
        assert_eq!(dev["plugins"]["updater"]["endpoints"], serde_json::json!([]), "never the real release");
        let hooks = dev["bundle"]["windows"]["nsis"]["installerHooks"].as_str().unwrap();
        assert_eq!(hooks, "nsis/dev-hooks.nsh");
        let base = PathBuf::from("C:\\x");
        let env = test_identity_env(dev["identifier"].as_str().unwrap(), dev["productName"].as_str().unwrap(), &base);
        assert_eq!(PathBuf::from(&env.unwrap()[0].1), base.join("Statspad Dev"));

        let nsh = include_str!("../nsis/dev-hooks.nsh");
        let code: Vec<&str> = nsh.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with(';')).collect();
        for bad in ["purge", "path add", "path remove", "--autostart", "CurrentVersion", "statspad-app.exe", "MessageBox"] {
            assert!(!code.iter().any(|l| l.contains(bad)), "dev hooks must not use {bad:?}");
        }
        assert!(code.contains(&r#"!define DEV_DATA "$APPDATA\Statspad Dev""#));
        let deletes: Vec<&&str> = code.iter().filter(|l| l.to_lowercase().starts_with("rmdir")).collect();
        assert_eq!(deletes, [&r#"RMDir /r "$INSTDIR\server""#, &r#"RMDir /r "${DEV_DATA}""#]);
    }

    #[test]
    fn data_dir_follows_statspad_data() {
        std::env::set_var("STATSPAD_DATA", std::env::temp_dir().join("statspad-x"));
        assert_eq!(data_dir(), std::env::temp_dir().join("statspad-x"));
        std::env::remove_var("STATSPAD_DATA");
        assert!(data_dir().ends_with(if cfg!(target_os = "linux") { "statspad" } else { "Statspad" }));
    }
}
