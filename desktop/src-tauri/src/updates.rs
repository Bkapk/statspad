//! Updates: the Tauri updater, the only thing that checks for and installs a new Statspad.
//!
//! From v0.9.0 the tray checks by itself (the maintainer's launch decision): shortly after it starts and
//! then every 6 hours. A newer release is downloaded and verified in the background and the tray says "Update ready,
//! restart"; nothing restarts until the person clicks it (or the server's one-click update asks). The person can turn
//! the automatic check off: the tray's "Check for updates automatically" tick, or the server's Settings page through
//! the loopback link (GET/POST /update/auto). The choice lives in the data folder (AUTO_FILE). A failed check or
//! download stays quiet (one line in the log) and is tried again later, sooner at first (retry_after).
//!
//! Privacy: a check is one plain GET of latest.json at the fixed address in tauri.conf.json. No install ID, no
//! query string, no extra headers (the updater's own Accept and User-Agent only), no telemetry. The download is a
//! plain GET of the installer named in that file, with the same User-Agent and no header of its own, over https only
//! (redirects too), and stops at MAX_DOWNLOAD bytes. A slow line still finishes it: the download has an idle
//! timeout, not the check's 60-second total (DOWNLOAD_TIMEOUTS). Tests below pin all of this.
//!
//! Trust: the release's latest.json lists one installer per platform with a minisign signature. The updater
//! downloads the installer and verifies it against the public key built into this app (tauri.conf.json,
//! plugins.updater.pubkey) before anything runs; requireSignedVersion also rejects a signature that doesn't name
//! the version it signs, so an old signed installer can't be replayed as a newer one. The endpoint is https on
//! github.com. A verified installer waits for the restart in a cache folder (Engine, CACHE_DIR), not in memory; at
//! the restart it is read back and verified again against the release's signature before it runs, so a file swapped
//! on disk is refused. Before any waiting install starts, the release feed is asked again (Engine::confirm): a pulled
//! release is dropped, a replacement is downloaded and verified instead, and with no answer from the feed nothing
//! installs. On Windows the installer runs in passive mode with /UPDATE: it stops this app (and so the server),
//! replaces the program files, keeps the data folder and keychain entries, and starts the app again.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use tauri::{AppHandle, Runtime};
use tauri_plugin_updater::{Error, Update, UpdaterExt};

/// How often the tray asks, once it has asked at start.
pub const CHECK_EVERY: Duration = Duration::from_secs(6 * 3600);
/// The first check after the app starts: late enough not to slow the start, soon enough to count as "at start".
pub const FIRST_WAIT: Duration = Duration::from_secs(60);
/// After a failure: 15 minutes, then 30, 60 ... never longer than CHECK_EVERY.
pub const RETRY_FIRST: Duration = Duration::from_secs(15 * 60);
/// A round skipped because another update operation was running (the person's check, an install) comes back soon.
pub const BUSY_RETRY: Duration = Duration::from_secs(2 * 60);
/// The automatic check's on/off choice, in the data folder: {"auto": false} turns it off; anything else is on.
pub const AUTO_FILE: &str = "update-check.json";

pub struct Failure {
    pub kind: &'static str,
    pub msg: String,
}

/// How a failed check or download is told apart: "none" (the updater's ReleaseNotFound: no release is published, but
/// the plugin gives it for every non-2xx answer, so a 403 or 503 lands here too: worded "no update available right
/// now", never "up to date" and never "couldn't reach GitHub") and "offline" (no network, a timeout, a broken answer;
/// "couldn't reach GitHub") are calm, never shown as an error; everything else (a bad signature, a bad version, a non-https address) is
/// "rejected", a real error.
pub fn failure(e: Error) -> Failure {
    let kind = match e {
        Error::ReleaseNotFound => "none",
        Error::Reqwest(_) | Error::Network(_) | Error::Io(_) => "offline",
        _ => "rejected",
    };
    Failure { kind, msg: e.to_string() }
}

/// The check (latest.json, a few hundred bytes): the whole request, from connecting to the last byte.
pub const CHECK_TIMEOUT: Duration = Duration::from_secs(60);

fn updater<R: Runtime>(app: &AppHandle<R>) -> Result<tauri_plugin_updater::Updater, Failure> {
    app.updater_builder()
        .timeout(CHECK_TIMEOUT)
        // stricter than the plugin's default (newer only): a release build never takes a pre-release (offer_ok)
        .version_comparator(|current, release| {
            offer_ok(current.pre.is_empty(), release.version.pre.is_empty(), release.version > current)
        })
        // Windows: the installer restarts the app with this app's own arguments after /ARGS; this one is appended
        // to them, so the restarted tray app comes back quietly instead of opening the setup page in the browser.
        .installer_arg(RESTART_ARG)
        .build()
        .map_err(failure)
}

/// What the restarted app gets after an update (main.rs: `--hidden`, no page).
pub const RESTART_ARG: &str = "--hidden";

/// May the offered version replace the running one? Only a newer one (semver), and a release build (X.Y.Z) only
/// another release: 0.9.0 never takes 0.9.1-dev.1, although semver counts it as newer. A dev build (0.9.0-dev.3)
/// takes newer dev builds and releases. The release workflow and release_check's vX.Y.Z tag rule already keep dev
/// versions out of the published latest.json; this is the second fence.
pub fn offer_ok(current_is_release: bool, offered_is_release: bool, newer: bool) -> bool {
    newer && (offered_is_release || !current_is_release)
}

/// Is a newer Statspad out? Some(update) when it is (offer_ok decides).
pub fn check<R: Runtime>(app: &AppHandle<R>) -> Result<Option<Update>, Failure> {
    let u = updater(app)?;
    tauri::async_runtime::block_on(async move { u.check().await }).map_err(failure)
}

/// The largest installer the app downloads or reads back from its cache folder: the real one is about 70 MB. A
/// larger answer (a broken or hostile server, a file grown on disk) is refused before it fills the memory.
pub const MAX_DOWNLOAD: u64 = 256 * 1024 * 1024;

/// The download's User-Agent: the same as the updater's own for the check (a test compares the two requests).
const DOWNLOAD_AGENT: &str = "tauri-plugin-updater/2.14.1";

fn too_big(cap: u64) -> Failure {
    Failure { kind: "rejected", msg: format!("the installer is larger than {cap} bytes, the most Statspad accepts") }
}

/// How long the installer download may take. Not CHECK_TIMEOUT: that one covers the whole request, so a ~70 MB
/// installer would need about 9.5 Mbit/s to finish in time, and a slower line would never update. Instead: a
/// connect timeout, an idle timeout (no byte for that long: the line is gone), and a total long enough for the
/// largest allowed file (MAX_DOWNLOAD) at 1 Mbit/s, which still ends a server that sends a byte now and then forever.
pub struct Timeouts {
    pub connect: Duration,
    pub idle: Duration,
    pub total: Duration,
}

pub const DOWNLOAD_TIMEOUTS: Timeouts = Timeouts {
    connect: Duration::from_secs(30),
    idle: Duration::from_secs(60),
    total: Duration::from_secs(2 * 3600),
};

/// The redirects a download follows (reqwest's own default), each to https only.
const MAX_REDIRECTS: usize = 10;

/// May this address be fetched over plain http? Never in a release build: the download and every redirect are
/// https only. In the tests and a local updater test build (feature test-updates) a loopback address may be http,
/// the same rule as the test endpoint (test_endpoint, loopback).
fn plain_http_ok(u: &url::Url) -> bool {
    cfg!(any(test, feature = "test-updates")) && loopback(u)
}

/// Download and verify the installer of `update`. The bytes are what install() runs; a signature that doesn't
/// match the built-in key, a changed byte or a signature for another version fails here. At most `cap` bytes.
pub fn fetch(update: &Update, cap: u64) -> Result<Vec<u8>, Failure> {
    fetch_within(update, cap, &DOWNLOAD_TIMEOUTS)
}

/// fetch with the given timeouts (the tests use short ones).
///
/// The updater's own download (Update::download) keeps the whole answer in memory with no limit, so this one does
/// the same plain GET (the release's proxy settings, the updater's User-Agent, no header of its own), over https
/// only, and stops at `cap` bytes: at once when the answer announces a larger size, else as soon as more than `cap`
/// bytes have arrived (an answer without a Content-Length). Then the same verification as Update::download.
fn fetch_within(update: &Update, cap: u64, t: &Timeouts) -> Result<Vec<u8>, Failure> {
    let offline = |e: reqwest::Error| {
        // a redirect to plain http (or too many) is the release's fault, not the line's: no point retrying soon
        let kind = if e.is_redirect() || e.is_builder() { "rejected" } else { "offline" };
        Failure { kind, msg: format!("download failed: {e}") }
    };
    let url = &update.download_url;
    if url.scheme() != "https" && !plain_http_ok(url) {
        return Err(Failure { kind: "rejected", msg: format!("the installer's address isn't https: {url}") });
    }
    let redirects = reqwest::redirect::Policy::custom(|a| {
        if a.previous().len() >= MAX_REDIRECTS {
            a.error("too many redirects")
        } else if a.url().scheme() == "https" || plain_http_ok(a.url()) {
            a.follow()
        } else {
            a.error("the download was redirected to an address that isn't https")
        }
    });
    let mut client = reqwest::Client::builder()
        .user_agent(DOWNLOAD_AGENT)
        .https_only(!plain_http_ok(url))
        .redirect(redirects)
        .connect_timeout(t.connect)
        .read_timeout(t.idle)
        .timeout(t.total);
    if update.no_proxy {
        client = client.no_proxy();
    } else if let Some(p) = &update.proxy {
        client = client.proxy(reqwest::Proxy::all(p.as_str()).map_err(offline)?);
    }
    let client = client.build().map_err(offline)?;
    let bytes = tauri::async_runtime::block_on(async {
        let mut res = client.get(update.download_url.clone()).send().await.map_err(offline)?;
        if !res.status().is_success() {
            return Err(Failure { kind: "offline", msg: format!("download failed with status {}", res.status()) });
        }
        if res.content_length().is_some_and(|n| n > cap) {
            return Err(too_big(cap));
        }
        let mut buf = Vec::new();
        while let Some(chunk) = res.chunk().await.map_err(offline)? {
            if (buf.len() + chunk.len()) as u64 > cap {
                return Err(too_big(cap));
            }
            buf.extend_from_slice(&chunk);
        }
        Ok(buf)
    })?;
    update.verify(&bytes).map_err(failure)?;
    Ok(bytes)
}

/// A waiting installer read back from the cache folder, or None when it is missing, unreadable or larger than
/// `cap` (never more than `cap` + 1 bytes are read, whatever the file's size).
fn read_capped(path: &Path, cap: u64) -> Option<Vec<u8>> {
    use std::io::Read;
    let f = std::fs::File::open(path).ok()?;
    if f.metadata().ok()?.len() > cap {
        return None;
    }
    let mut buf = Vec::new();
    f.take(cap + 1).read_to_end(&mut buf).ok()?;
    (buf.len() as u64 <= cap).then_some(buf)
}

/// Check, then download and verify (the tests' one-step round; the tray does the two steps itself, main.rs
/// fetch_update). Err(kind "current") when there is nothing newer.
#[cfg(test)]
pub fn download<R: Runtime>(app: &AppHandle<R>) -> Result<(Update, Vec<u8>), Failure> {
    let Some(update) = check(app)? else {
        return Err(Failure { kind: "current", msg: "Statspad is already the newest".into() });
    };
    let bytes = fetch(&update, MAX_DOWNLOAD)?;
    Ok((update, bytes))
}

pub fn install(update: &Update, bytes: &[u8]) -> Result<(), Failure> {
    update.install(bytes).map_err(failure)
}

// ---------- the automatic check ----------

/// Is the automatic check on? Only an explicit {"auto": false} turns it off: no file (the default since v0.9.0),
/// an unreadable one or anything else means on.
pub fn auto_on(data: &Path) -> bool {
    let off = std::fs::read_to_string(data.join(AUTO_FILE))
        .ok()
        .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
        .and_then(|v| v.get("auto").and_then(serde_json::Value::as_bool))
        == Some(false);
    !off
}

/// Save the choice: written to a temporary file first, then renamed over the old one.
pub fn set_auto(data: &Path, on: bool) -> std::io::Result<()> {
    std::fs::create_dir_all(data)?;
    let tmp = data.join(format!("{AUTO_FILE}.tmp"));
    std::fs::write(&tmp, serde_json::json!({ "auto": on }).to_string())?;
    std::fs::rename(&tmp, data.join(AUTO_FILE))
}

/// How long to wait before the next automatic check after `failures` failures in a row (0: the regular wait).
pub fn retry_after(failures: u32) -> Duration {
    if failures == 0 {
        return CHECK_EVERY;
    }
    let doubled = RETRY_FIRST.saturating_mul(1u32 << (failures - 1).min(16));
    doubled.min(CHECK_EVERY)
}

/// Does this build check by itself? Releases (X.Y.Z) do. A dev build (0.9.0-dev.3) trusts the TEST key, so every
/// real release would be downloaded and then refused: it checks only from the tray menu, or automatically when it
/// is a local updater test build (feature test-updates, STATSPAD_UPDATE_URL).
pub fn checks_by_itself(version: &str, test_build: bool) -> bool {
    test_build || !version.contains('-')
}

/// A number that differs from run to run (the clock's nanoseconds mixed with the process id; it names nobody).
/// Kept under 2^53 so every JSON reader keeps it exact.
fn new_session() -> u64 {
    let ns = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_nanos() as u64);
    (ns ^ ((std::process::id() as u64) << 20)) & ((1u64 << 53) - 1)
}

/// How the last check ended (the automatic one, the tray's, or one the server asked for): when (Unix seconds),
/// and the failure, if it failed. Only in memory: a restart starts with none.
pub struct LastCheck {
    pub at: u64,
    /// The record's number, counting up from 1 for each record this run: unlike `at` (whole seconds), it orders two
    /// records made in the same second, so a later check never wipes an earlier failure the server hasn't read yet.
    pub seq: u64,
    pub failed: Option<(&'static str, String)>,
}

impl LastCheck {
    pub fn now(seq: u64, failed: Option<&Failure>) -> Self {
        let at = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs());
        LastCheck { at, seq, failed: failed.map(|f| (f.kind, f.msg.clone())) }
    }
}

// ---------- the tray's update state ----------

/// The cache folder for a verified installer waiting for the restart: under the temp folder, named after the product
/// (so the Dev identity has its own). Only this app's own `<version>.verified` and `.part` files are written or removed there.
pub fn cache_dir(product: &str) -> PathBuf {
    std::env::temp_dir().join(format!("{product}-update-cache"))
}

/// A verified installer waiting for the restart: the release it belongs to and its file in the cache folder.
pub struct Ready {
    pub update: Update,
    pub file: PathBuf,
}

/// What a check round left: the version waiting for the restart (None: Statspad is the newest, or the check failed
/// with nothing waiting), and a version that was waiting and is gone (pulled or replaced).
pub struct Outcome {
    pub ready: Option<String>,
    pub dropped: Option<String>,
}

/// Holding it means no other update operation runs (check, download, install). Dropping it frees the way. It can
/// move to another thread (the server's one-click install answers first, then installs).
pub struct Busy(Arc<AtomicBool>);

impl Drop for Busy {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

/// The tray's update state: one operation at a time, the verified installer waiting, and how the last check ended.
pub struct Engine {
    busy: Arc<AtomicBool>,
    ready: Mutex<Option<Ready>>,
    last: Mutex<Option<LastCheck>>,
    seq: AtomicU64,
    /// Random per run: the record numbers restart with the tray, and this tells the server it is a new run.
    session: u64,
    cache: PathBuf,
    /// The size limit for downloads and cached files (MAX_DOWNLOAD; the tests use smaller ones).
    cap: u64,
}

impl Engine {
    /// A new state; whatever an earlier run left in the cache folder is removed (its release isn't known any more).
    pub fn new(cache: PathBuf) -> Self {
        let e = Engine {
            busy: Arc::new(AtomicBool::new(false)),
            ready: Mutex::new(None),
            last: Mutex::new(None),
            seq: AtomicU64::new(0),
            session: new_session(),
            cache,
            cap: MAX_DOWNLOAD,
        };
        e.clear_cache(None);
        e
    }

    /// Start an operation, or None when another one runs.
    pub fn begin(&self) -> Option<Busy> {
        self.busy.compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst).ok()?;
        Some(Busy(self.busy.clone()))
    }

    pub fn ready_version(&self) -> Option<String> {
        self.ready.lock().unwrap().as_ref().map(|r| r.update.version.clone())
    }

    /// GET /update/state (see state_json).
    pub fn state(&self, current: &str, auto: bool, automatic: bool) -> serde_json::Value {
        let mut v = state_json(current, auto, automatic, self.ready_version().as_deref(), self.last.lock().unwrap().as_ref());
        v["session"] = serde_json::json!(self.session);
        v
    }

    fn note(&self, failed: Option<&Failure>) {
        let seq = self.seq.fetch_add(1, Ordering::SeqCst) + 1;
        *self.last.lock().unwrap() = Some(LastCheck::now(seq, failed));
    }

    /// Record a failure that came after a successful check (a download, a verification, an install) in the state, so
    /// the server shows it, and hand it back. It is a new record: a check that follows replaces it, not the reverse.
    pub fn record(&self, e: Failure) -> Failure {
        self.note(Some(&e));
        e
    }

    /// Forget the waiting installer, and its file. Returns its version.
    fn drop_ready(&self) -> Option<String> {
        let gone = self.ready.lock().unwrap().take()?;
        let _ = std::fs::remove_file(&gone.file);
        Some(gone.update.version)
    }

    /// Remove our cached installers (and half-written `.part` files a crash left) except `keep`.
    fn clear_cache(&self, keep: Option<&Path>) {
        let Ok(entries) = std::fs::read_dir(&self.cache) else { return };
        for e in entries.flatten() {
            let ours = e.file_type().is_ok_and(|t| t.is_file())
                && (e.file_name().to_string_lossy().ends_with(".verified")
                    || e.file_name().to_string_lossy().ends_with(".part"));
            if ours && Some(e.path().as_path()) != keep {
                let _ = std::fs::remove_file(e.path());
            }
        }
    }

    /// Keep verified bytes for the restart: written to the cache folder (a temporary name first), not held in memory.
    pub fn keep(&self, update: Update, bytes: &[u8]) -> Result<String, Failure> {
        let safe = update.version.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '+'));
        if !safe || update.version.is_empty() {
            return Err(Failure { kind: "rejected", msg: "the release's version isn't a plain version".into() });
        }
        let io = |e: std::io::Error| Failure { kind: "not_saved", msg: format!("couldn't keep the update: {e}") };
        std::fs::create_dir_all(&self.cache).map_err(io)?;
        let file = self.cache.join(format!("{}.verified", update.version));
        let tmp = self.cache.join(format!("{}.part", update.version));
        std::fs::write(&tmp, bytes).map_err(io)?;
        std::fs::rename(&tmp, &file).map_err(io)?;
        let version = update.version.clone();
        let old = self.ready.lock().unwrap().replace(Ready { update, file: file.clone() });
        if let Some(old) = old {
            if old.file != file {
                let _ = std::fs::remove_file(old.file);
            }
        }
        self.clear_cache(Some(&file));
        Ok(version)
    }

    /// One check of the release feed, recorded for GET /update/state whether it worked or not. When nothing newer is
    /// offered any more, a waiting installer is dropped (its release was pulled). Some(update) when one is offered.
    pub fn check<R: Runtime>(&self, _busy: &Busy, app: &AppHandle<R>) -> Result<(Option<Update>, Option<String>), Failure> {
        let r = check(app);
        self.note(r.as_ref().err());
        let found = r?;
        let dropped = if found.is_none() { self.drop_ready() } else { None };
        Ok((found, dropped))
    }

    /// One round: check, and when a newer release is out, download and verify it and keep it for the restart. A
    /// failed check or download leaves a waiting installer as it is (it is confirmed again before it runs).
    pub fn round<R: Runtime>(&self, busy: &Busy, app: &AppHandle<R>) -> Result<Outcome, Failure> {
        let (found, dropped) = self.check(busy, app)?;
        let Some(update) = found else { return Ok(Outcome { ready: None, dropped }) };
        let have = self.ready_version();
        if have.as_deref() == Some(update.version.as_str()) {
            return Ok(Outcome { ready: have, dropped: None });
        }
        let bytes = fetch(&update, self.cap).map_err(|e| self.record(e))?;
        let ready = self.keep(update, &bytes).map_err(|e| self.record(e))?;
        Ok(Outcome { ready: Some(ready), dropped: have })
    }

    /// Before an install (the tray's "Update ready, restart" or the server's one-click update): ask the feed again
    /// and return what to install, the version offered now and its verified bytes.
    /// - The waiting version is still offered: its file, read back and verified against the fresh signature.
    /// - Another version is offered (a replacement): the waiting one is dropped; the new one is downloaded and verified.
    /// - Nothing newer is offered (pulled): the waiting one is dropped; Err kind "current".
    /// - The feed doesn't answer or its answer is broken: nothing installs and the waiting one stays; Err with the
    ///   check's kind ("offline" or "rejected").
    pub fn confirm<R: Runtime>(&self, busy: &Busy, app: &AppHandle<R>) -> Result<(Update, Vec<u8>), Failure> {
        let had = self.ready_version();
        let (found, _dropped) = self.check(busy, app).map_err(|e| Failure {
            kind: e.kind,
            msg: format!("couldn't confirm the update with the release feed, so it didn't start: {}", e.msg),
        })?;
        let Some(update) = found else {
            let msg = if had.is_some() { "the update that was ready is no longer offered" } else { "Statspad is already the newest" };
            return Err(Failure { kind: "current", msg: msg.into() });
        };
        if had.as_deref() == Some(update.version.as_str()) {
            let file = self.ready.lock().unwrap().as_ref().map(|r| r.file.clone());
            // read back with the same size limit as the download: a file grown past it is not read, but dropped
            if let Some(bytes) = file.and_then(|f| read_capped(&f, self.cap)) {
                if update.verify(&bytes).is_ok() {
                    self.ready.lock().unwrap().take(); // its file goes after the install, or keep() writes it again
                    return Ok((update, bytes));
                }
            }
        }
        self.drop_ready();
        let bytes = fetch(&update, self.cap).map_err(|e| self.record(e))?;
        Ok((update, bytes))
    }
}

/// When the automatic check runs next: soon after a round skipped for another operation (busy), else the regular
/// pace after `failures` failures in a row (retry_after).
pub fn wait_after(busy: bool, failures: u32) -> Duration {
    if busy { BUSY_RETRY } else { retry_after(failures) }
}

/// GET /update/state over the loopback link: everything the server shows about updates (Settings, setup, the
/// screens' "Update ready" banner), from what this app already knows. Never asks GitHub.
pub fn state_json(
    current: &str,
    auto: bool,
    automatic: bool,
    ready: Option<&str>,
    last: Option<&LastCheck>,
) -> serde_json::Value {
    serde_json::json!({
        "current": current,
        "auto": auto,                     // the person's switch (on unless turned off)
        "automatic": automatic && auto,   // checks by itself right now (never in a dev build)
        "ready": ready,                   // a downloaded, verified version waiting for the restart
        "last_check": last.map(|l| l.at),
        "seq": last.map_or(0, |l| l.seq),  // counts every record (check or failure), so same-second ones keep order
        "last_error": last.and_then(|l| l.failed.as_ref()).map(|(kind, msg)| serde_json::json!({"kind": kind, "msg": msg})),
    })
}

// ---------- old downloads ----------

/// The updater keeps each downloaded installer in its own temp folder and can't remove it, since the installer
/// runs from there (about 70 MB each). A started app removes the ones older than an hour, so an installer that is
/// still finishing is left alone. Best effort: failures are ignored.
pub fn remove_old_downloads(product: &str) {
    remove_downloads_in(&std::env::temp_dir(), product, Duration::from_secs(3600));
}

/// Only what tauri-plugin-updater 2.x itself makes (updater.rs, make_temp_dir and write_to_temp) is removed:
/// a real folder (not a link) named exactly `<product>-<version>-updater-<6 random letters or digits>`, where
/// <version> starts with a digit, holding nothing but that version's `<product>-<version>-installer.exe` (or
/// .msi), or nothing at all. Anything else, such as a person's `Statspad-backup-updater-manual`, stays.
/// Returns what it removed.
fn remove_downloads_in(base: &Path, product: &str, max_age: Duration) -> Vec<PathBuf> {
    let mut removed = Vec::new();
    let Ok(entries) = std::fs::read_dir(base) else { return removed };
    for e in entries.flatten() {
        let is_dir = e.file_type().is_ok_and(|t| t.is_dir()); // file_type doesn't follow links or junctions
        let old = e.metadata().and_then(|m| m.modified()).ok()
            .and_then(|t| t.elapsed().ok())
            .is_some_and(|age| age > max_age);
        if !(is_dir && old) {
            continue;
        }
        let name = e.file_name().to_string_lossy().into_owned();
        let Some(version) = download_version(product, &name) else { continue };
        if only_the_installer(&e.path(), product, version) && std::fs::remove_dir_all(e.path()).is_ok() {
            removed.push(e.path());
        }
    }
    removed
}

/// The version in an updater download folder's name, when the name has the updater's exact format.
fn download_version<'a>(product: &str, name: &'a str) -> Option<&'a str> {
    let (version, random) = name.strip_prefix(product)?.strip_prefix('-')?.rsplit_once("-updater-")?;
    let version_ok = version.starts_with(|c: char| c.is_ascii_digit())
        && version.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '+'));
    let random_ok = random.len() == 6 && random.chars().all(|c| c.is_ascii_alphanumeric());
    (version_ok && random_ok).then_some(version)
}

fn only_the_installer(dir: &Path, product: &str, version: &str) -> bool {
    let Ok(entries) = std::fs::read_dir(dir) else { return false };
    let names = [format!("{product}-{version}-installer.exe"), format!("{product}-{version}-installer.msi")];
    let mut seen = 0;
    for e in entries {
        let Ok(e) = e else { return false };
        let file = e.file_type().is_ok_and(|t| t.is_file());
        if !file || !names.iter().any(|n| e.file_name() == n.as_str()) {
            return false;
        }
        seen += 1;
    }
    seen <= 1
}

/// Local updater tests only (built with `--features test-updates`, never in a release): STATSPAD_UPDATE_URL
/// replaces the update endpoint when it is a loopback address (127.0.0.1, localhost or [::1]); plain http is then
/// allowed for that one endpoint. Signatures are still checked against the built-in public key. Returns the
/// endpoint in use, for the log.
#[cfg(feature = "test-updates")]
pub fn test_endpoint(ctx: &mut tauri::Context<tauri::Wry>) -> Option<String> {
    let raw = std::env::var("STATSPAD_UPDATE_URL").ok()?;
    let u = url::Url::parse(&raw).ok()?;
    if !loopback(&u) {
        return None;
    }
    let up = ctx.config_mut().plugins.0.get_mut("updater")?;
    up["endpoints"] = serde_json::json!([raw]);
    if u.scheme() == "http" {
        up["dangerousInsecureTransportProtocol"] = serde_json::json!(true);
    }
    Some(raw)
}

/// A local test identity ("Statspad Dev", main.rs) never asks GitHub: a real release would install the real Statspad
/// over the copy on this PC. With no address every check fails quietly; a loopback test server (test_endpoint) is
/// the only way it gets an update.
pub fn no_endpoints<R: Runtime>(ctx: &mut tauri::Context<R>) {
    if let Some(up) = ctx.config_mut().plugins.0.get_mut("updater") {
        up["endpoints"] = serde_json::json!([]);
    }
}

pub fn loopback(u: &url::Url) -> bool {
    matches!(u.scheme(), "http" | "https")
        && matches!(u.host_str(), Some("127.0.0.1") | Some("localhost") | Some("[::1]"))
        && u.username().is_empty()
        && u.password().is_none()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use url::Url;

    #[test]
    fn only_the_updaters_exact_folder_names_count() {
        assert_eq!(download_version("Statspad", "Statspad-0.1.1-updater-mVlR14"), Some("0.1.1"));
        assert_eq!(download_version("Statspad", "Statspad-1.20.3-beta.1-updater-AbC123"), Some("1.20.3-beta.1"));
        assert_eq!(download_version("Statspad Dev", "Statspad Dev-0.9.0-dev.2-updater-AbC123"), Some("0.9.0-dev.2"));
        for keep in ["Statspad", "Statspad-0.1.1-updater-", "Statspad--updater-abcdef", "statspad-0.1.1-updater-abcdef",
                     "Statspad-tests-abcdef", "Statspad-build-0.1.1", "Other-0.1.1-updater-abcdef",
                     "StatspadX-0.1.1-updater-abcdef", "Statspad-0 1-updater-abcdef", "Statspad-0.1.1-updater-x",
                     "Statspad-0.1.1-updater-abcdefg", "Statspad-0.1.1-updater-abc.de",
                     "Statspad-backup-updater-manual", "Statspad-v0.1.1-updater-abcdef"] {
            assert_eq!(download_version("Statspad", keep), None, "{keep}");
        }
        // the dev identity never cleans up the real app's downloads, and the other way round
        assert_eq!(download_version("Statspad", "Statspad Dev-0.9.0-updater-abcdef"), None);
        assert_eq!(download_version("Statspad Dev", "Statspad-0.9.0-updater-abcdef"), None);
    }

    #[test]
    fn cleanup_removes_only_old_updater_downloads() {
        let base = std::env::temp_dir().join(format!("statspad-cleanup-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        let mk = |name: &str, files: &[&str]| {
            let d = base.join(name);
            fs::create_dir_all(&d).unwrap();
            for f in files {
                fs::write(d.join(f), b"x").unwrap();
            }
            d
        };
        let ours = mk("Statspad-0.1.1-updater-mVlR14", &["Statspad-0.1.1-installer.exe"]);
        let empty = mk("Statspad-0.1.2-updater-Zz9Yy8", &[]);
        let proofs = mk("Statspad-backup-updater-manual", &["notes.txt"]); // someone else's folder
        let lookalike = mk("Statspad-0.1.1-updater-abc123", &["Statspad-0.1.1-installer.exe", "my-file.txt"]);
        let wrong_version = mk("Statspad-0.1.3-updater-qwerty", &["Statspad-0.1.1-installer.exe"]);
        let nested = mk("Statspad-0.1.4-updater-nested", &[]);
        fs::create_dir(nested.join("keep")).unwrap();
        fs::write(base.join("Statspad-0.1.5-updater-afile1"), b"a file, not a folder").unwrap();

        // nothing is old enough with an hour's limit: all stay
        assert!(remove_downloads_in(&base, "Statspad", Duration::from_secs(3600)).is_empty());
        std::thread::sleep(Duration::from_millis(50));
        let mut gone = remove_downloads_in(&base, "Statspad", Duration::from_millis(1));
        gone.sort();
        let mut want = vec![ours.clone(), empty.clone()];
        want.sort();
        assert_eq!(gone, want);
        assert!(!ours.exists() && !empty.exists());
        for kept in [&proofs, &lookalike, &wrong_version, &nested] {
            assert!(kept.exists(), "{}", kept.display());
        }
        assert!(base.join("Statspad-0.1.5-updater-afile1").exists());
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn only_loopback_endpoints_count_as_test_endpoints() {
        for ok in ["http://127.0.0.1:8123/latest.json", "http://localhost:9/x.json", "https://[::1]:7/l.json"] {
            assert!(loopback(&Url::parse(ok).unwrap()), "{ok}");
        }
        for bad in ["http://192.168.1.5/latest.json", "https://github.com/x/latest.json", "file:///C:/latest.json",
                    "http://127.0.0.1.evil.example/latest.json", "http://user:pw@127.0.0.1/latest.json",
                    "ftp://127.0.0.1/latest.json"] {
            assert!(!loopback(&Url::parse(bad).unwrap()), "{bad}");
        }
    }

    #[test]
    fn the_automatic_check_is_on_unless_turned_off() {
        let dir = std::env::temp_dir().join(format!("statspad-auto-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        assert!(auto_on(&dir), "no data folder yet: on (the v0.9.0 default)");
        set_auto(&dir, false).unwrap();
        assert!(!auto_on(&dir));
        set_auto(&dir, true).unwrap();
        assert!(auto_on(&dir));
        for (text, want) in [("{\"auto\": false}", false), ("{\"auto\": true}", true), ("{}", true),
                             ("not json", true), ("{\"auto\": \"no\"}", true), ("[false]", true), ("", true)] {
            fs::write(dir.join(AUTO_FILE), text).unwrap();
            assert_eq!(auto_on(&dir), want, "{text:?}");
        }
        assert!(!dir.join(format!("{AUTO_FILE}.tmp")).exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn failures_are_retried_sooner_then_at_the_regular_pace() {
        assert_eq!(CHECK_EVERY, Duration::from_secs(6 * 3600), "every 6 hours");
        assert!(FIRST_WAIT <= Duration::from_secs(120), "soon after the start");
        assert_eq!(retry_after(0), CHECK_EVERY);
        assert_eq!(retry_after(1), Duration::from_secs(15 * 60));
        assert_eq!(retry_after(2), Duration::from_secs(30 * 60));
        assert_eq!(retry_after(3), Duration::from_secs(60 * 60));
        assert_eq!(retry_after(5), Duration::from_secs(4 * 3600));
        for n in [6, 7, 31, 32, 1000, u32::MAX] {
            assert_eq!(retry_after(n), CHECK_EVERY, "{n}");
        }
    }

    #[test]
    fn the_state_the_server_shows_comes_from_the_tray_alone() {
        let s = state_json("0.9.0", true, true, None, None);
        assert_eq!(s, serde_json::json!({"current": "0.9.0", "auto": true, "automatic": true, "ready": null,
                                         "last_check": null, "seq": 0, "last_error": null}));
        let fail = Failure { kind: "offline", msg: "no network".into() };
        let last = LastCheck::now(1, Some(&fail));
        assert!(last.at > 1_700_000_000);
        let s = state_json("0.9.0", false, true, Some("0.9.1"), Some(&last));
        assert_eq!(s["automatic"], false, "turned off: not automatic");
        assert_eq!(s["ready"], "0.9.1");
        assert_eq!(s["last_error"], serde_json::json!({"kind": "offline", "msg": "no network"}));
        assert_eq!(state_json("0.9.0-dev.2", true, false, None, Some(&LastCheck::now(1, None)))["automatic"], false);
        assert_eq!(state_json("0.9.0", true, true, None, Some(&LastCheck::now(1, None)))["last_error"], serde_json::Value::Null);
    }

    #[test]
    fn releases_check_by_themselves_dev_builds_only_when_testing_updates() {
        assert!(checks_by_itself("0.9.0", false));
        assert!(checks_by_itself("1.2.3", false));
        assert!(!checks_by_itself("0.9.0-dev.3", false));
        assert!(checks_by_itself("0.9.0-dev.3", true));
    }

    /// The configured address: one fixed https file on github.com, with nothing that could carry data about this
    /// PC (no {{current_version}}/{{target}}/{{arch}} placeholders, no query, no fragment).
    #[test]
    fn the_update_address_is_one_plain_file_on_github() {
        let conf: serde_json::Value =
            serde_json::from_str(include_str!("../tauri.conf.json")).expect("tauri.conf.json is JSON");
        let up = &conf["plugins"]["updater"];
        let ends = up["endpoints"].as_array().expect("endpoints");
        assert_eq!(ends.len(), 1);
        let raw = ends[0].as_str().unwrap();
        assert!(!raw.contains("{{"), "no placeholders: {raw}");
        let u = Url::parse(raw).unwrap();
        assert_eq!(u.scheme(), "https");
        assert_eq!(u.host_str(), Some("github.com"));
        assert_eq!(u.path(), "/Bkapk/statspad/releases/latest/download/latest.json");
        assert_eq!(u.query(), None);
        assert_eq!(u.fragment(), None);
        assert!(up.get("dangerousInsecureTransportProtocol").is_none(), "release config: https only");
        assert_eq!(up["requireSignedVersion"], serde_json::json!(true));
        // and the code adds no header or query of its own
        let src = include_str!("updates.rs");
        let code = src.split("#[cfg(test)]").next().unwrap();
        for banned in [".header(", ".headers(", ".endpoints(", ".configure_client("] {
            assert!(!code.contains(banned), "updates.rs must not call {banned}");
        }
        // one comparator, and only the stricter one (never a downgrade: offer_ok needs `newer`)
        assert_eq!(code.matches(".version_comparator(").count(), 1);
        assert!(code.contains("offer_ok(current.pre.is_empty(), release.version.pre.is_empty(), release.version > current)"));
    }

    // ---------- end to end against a fake "GitHub release" on loopback ----------
    //
    // A tiny_http server plays GitHub: /latest.json in the real format (what build.ps1 and tauri-action write) and
    // the "installer" (fixtures/updater/payload.bin, 64 KB of hashes, not a program). The fixture signatures were
    // made with the project's local TEST key and a throwaway key; the test
    // trusts the TEST public key only. Nothing is installed: install() is never called here.

    use std::sync::{Arc, Mutex};

    const FIXTURES: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/updater");

    fn fixture(name: &str) -> Vec<u8> {
        fs::read(format!("{FIXTURES}/{name}")).unwrap_or_else(|e| panic!("{name}: {e}"))
    }

    fn fixture_text(name: &str) -> String {
        String::from_utf8(fixture(name)).unwrap().trim().to_string()
    }

    #[derive(Clone, Debug)]
    struct Seen {
        method: String,
        url: String,
        headers: Vec<(String, String)>,
        body_len: usize,
    }

    /// Serve `latest` at /latest.json and `payload` at /Statspad-Setup.exe until the returned server is dropped.
    fn fake_github(latest: String, payload: Vec<u8>) -> (String, Arc<Mutex<Vec<Seen>>>, Arc<tiny_http::Server>) {
        let (base, seen, server, _feed) = fake_github_live(latest, payload);
        (base, seen, server)
    }

    /// The same, with the feed's latest.json changeable while it runs (a release pulled or replaced). An empty
    /// text answers 404.
    fn fake_github_live(latest: String, payload: Vec<u8>)
        -> (String, Arc<Mutex<Vec<Seen>>>, Arc<tiny_http::Server>, Arc<Mutex<String>>) {
        let server = Arc::new(tiny_http::Server::http("127.0.0.1:0").unwrap());
        let base = format!("http://127.0.0.1:{}", server.server_addr().to_ip().unwrap().port());
        let seen = Arc::new(Mutex::new(Vec::new()));
        let (s, log) = (server.clone(), seen.clone());
        let feed = Arc::new(Mutex::new(latest));
        let live = feed.clone();
        let b = base.clone();
        std::thread::spawn(move || {
            for mut req in s.incoming_requests() {
                let mut body = Vec::new();
                let _ = std::io::Read::read_to_end(req.as_reader(), &mut body);
                log.lock().unwrap().push(Seen {
                    method: req.method().to_string(),
                    url: req.url().to_string(),
                    headers: req.headers().iter().map(|h| (h.field.to_string().to_ascii_lowercase(),
                                                           h.value.to_string())).collect(),
                    body_len: body.len(),
                });
                let latest = live.lock().unwrap().replace("{BASE}", &b);
                let reply = match req.url() {
                    "/latest.json" if latest.is_empty() => {
                        tiny_http::Response::from_data(b"not found".to_vec()).with_status_code(404)
                    }
                    "/latest.json" => tiny_http::Response::from_data(latest.into_bytes()),
                    "/Statspad-Setup.exe" => tiny_http::Response::from_data(payload.clone()),
                    // the same file announced with a Content-Length, and without one (sent in chunks)
                    "/sized/Statspad-Setup.exe" => {
                        tiny_http::Response::from_data(payload.clone()).with_chunked_threshold(usize::MAX)
                    }
                    "/unsized/Statspad-Setup.exe" => {
                        let r = tiny_http::Response::new(200.into(), vec![], std::io::Cursor::new(payload.clone()),
                                                         None, None);
                        let _ = req.respond(r);
                        continue;
                    }
                    // a body with no length and no end
                    "/endless/Statspad-Setup.exe" => {
                        let _ = req.respond(tiny_http::Response::new(200.into(), vec![], std::io::repeat(7u8), None, None));
                        continue;
                    }
                    // a slow line: the installer in 4 KB pieces, 100 ms apart (about 1.6 s for the fixture)
                    "/slow/Statspad-Setup.exe" => {
                        let body = Paced { data: payload.clone(), pos: 0, piece: 4096, delay: Duration::from_millis(100) };
                        let _ = req.respond(tiny_http::Response::new(200.into(), vec![], body, Some(payload.len()), None));
                        continue;
                    }
                    // a line that goes quiet: 1 KB, then nothing for 3 s
                    "/stall/Statspad-Setup.exe" => {
                        let body = Paced { data: payload.clone(), pos: 0, piece: 1024, delay: Duration::from_secs(3) };
                        let _ = req.respond(tiny_http::Response::new(200.into(), vec![], body, Some(payload.len()), None));
                        continue;
                    }
                    // a server that keeps sending a little, forever (never idle, never done)
                    "/trickle/Statspad-Setup.exe" => {
                        let _ = req.respond(tiny_http::Response::new(200.into(), vec![], Trickle, None, None));
                        continue;
                    }
                    // redirects: to this server again (plain http on loopback, fine in tests), or to plain http
                    // elsewhere (never followed)
                    "/hop/Statspad-Setup.exe" => redirect(&format!("{b}/Statspad-Setup.exe")),
                    "/moved/Statspad-Setup.exe" => redirect("http://192.0.2.1/Statspad-Setup.exe"),
                    _ => tiny_http::Response::from_data(b"not found".to_vec()).with_status_code(404),
                };
                let _ = req.respond(reply);
            }
        });
        (base, seen, server, feed)
    }

    /// A body sent `piece` bytes at a time, `delay` apart.
    struct Paced {
        data: Vec<u8>,
        pos: usize,
        piece: usize,
        delay: Duration,
    }

    impl std::io::Read for Paced {
        fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
            if self.pos >= self.data.len() {
                return Ok(0);
            }
            if self.pos > 0 {
                std::thread::sleep(self.delay);
            }
            let n = self.piece.min(self.data.len() - self.pos).min(buf.len());
            buf[..n].copy_from_slice(&self.data[self.pos..self.pos + n]);
            self.pos += n;
            Ok(n)
        }
    }

    /// 8 KB every 100 ms, without end (one HTTP chunk each, so every piece really leaves).
    struct Trickle;

    impl std::io::Read for Trickle {
        fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
            std::thread::sleep(Duration::from_millis(100));
            let n = buf.len().min(8192);
            buf[..n].fill(7);
            Ok(n)
        }
    }

    fn redirect(to: &str) -> tiny_http::Response<std::io::Cursor<Vec<u8>>> {
        tiny_http::Response::from_data(Vec::new())
            .with_status_code(302)
            .with_header(tiny_http::Header::from_bytes(&b"Location"[..], to.as_bytes()).unwrap())
    }

    /// The real latest.json shape, pointing at the fake server.
    fn latest_json(version: &str, signature: &str) -> String {
        serde_json::json!({
            "version": version,
            "notes": format!("Statspad {version}: test release"),
            "pub_date": "2026-12-09T10:00:00Z",
            "platforms": {"windows-x86_64": {"signature": signature, "url": "{BASE}/Statspad-Setup.exe"},
                          "darwin-aarch64": {"signature": signature, "url": "{BASE}/Statspad-Setup.exe"},
                          "darwin-x86_64": {"signature": signature, "url": "{BASE}/Statspad-Setup.exe"},
                          "linux-x86_64": {"signature": signature, "url": "{BASE}/Statspad-Setup.exe"}}
        })
        .to_string()
    }

    /// A headless app (Tauri's mock runtime: no window, no tray) at `current`, trusting the TEST key and the fake
    /// server, with the release config's requireSignedVersion.
    fn app_at(current: &str, base: &str) -> tauri::App<tauri::test::MockRuntime> {
        app_from(ctx_at(current, base))
    }

    fn app_from(ctx: tauri::Context<tauri::test::MockRuntime>) -> tauri::App<tauri::test::MockRuntime> {
        tauri::test::mock_builder()
            .plugin(tauri_plugin_updater::Builder::new().build())
            .build(ctx)
            .expect("mock app")
    }

    fn ctx_at(current: &str, base: &str) -> tauri::Context<tauri::test::MockRuntime> {
        let mut ctx = tauri::test::mock_context(tauri::test::noop_assets());
        ctx.package_info_mut().version = current.parse().unwrap();
        ctx.config_mut().plugins.0.insert("updater".into(), serde_json::json!({
            "pubkey": fixture_text("TEST-pubkey.txt"),
            "endpoints": [format!("{base}/latest.json")],
            "requireSignedVersion": true,
            "dangerousInsecureTransportProtocol": true,
        }));
        ctx
    }

    fn sig(name: &str) -> String {
        fixture_text(name)
    }

    #[test]
    fn e2e_a_signed_release_is_found_downloaded_and_verified_with_plain_gets_only() {
        let (base, seen, _server) = fake_github(latest_json("0.9.1", &sig("payload-0.9.1.sig")), fixture("payload.bin"));
        let app = app_at("0.9.0", &base);
        let (update, bytes) = download(app.handle()).ok().expect("a verified update");
        assert_eq!(update.version, "0.9.1");
        assert_eq!(bytes, fixture("payload.bin"));

        // what left the "PC": two plain GETs, no body, no query, no headers beyond the updater's defaults
        let seen = seen.lock().unwrap().clone();
        let urls: Vec<_> = seen.iter().map(|s| (s.method.as_str(), s.url.as_str())).collect();
        assert_eq!(urls, [("GET", "/latest.json"), ("GET", "/Statspad-Setup.exe")]);
        let allowed = ["host", "accept", "user-agent", "accept-encoding", "connection", "range"];
        for s in &seen {
            assert_eq!(s.body_len, 0);
            for (name, value) in &s.headers {
                assert!(allowed.contains(&name.as_str()), "unexpected header {name}: {value}");
                if name == "user-agent" {
                    assert!(value.starts_with("tauri-plugin-updater/"), "the updater's own User-Agent: {value}");
                }
            }
        }
        // the download (our own, with a size limit) says exactly what the updater's check says
        let agent = |s: &Seen| s.headers.iter().find(|(n, _)| n == "user-agent").map(|(_, v)| v.clone());
        assert!(agent(&seen[0]).is_some());
        assert_eq!(agent(&seen[1]), agent(&seen[0]));
    }

    /// The fake release with its installer at another path of the fake server.
    fn latest_at(version: &str, signature: &str, path: &str) -> String {
        latest_json(version, signature).replace("{BASE}/Statspad-Setup.exe", &format!("{{BASE}}{path}"))
    }

    fn content_length(url: &str) -> Option<u64> {
        let url = url.to_string();
        tauri::async_runtime::block_on(async move { reqwest::get(url).await.unwrap().content_length() })
    }

    #[test]
    fn e2e_an_installer_over_the_size_limit_is_refused_with_or_without_a_content_length() {
        let payload = fixture("payload.bin");
        let n = payload.len() as u64;
        for (path, announced) in [("/sized/Statspad-Setup.exe", Some(n)), ("/unsized/Statspad-Setup.exe", None)] {
            let (base, _seen, _server) = fake_github(latest_at("0.9.1", &sig("payload-0.9.1.sig"), path), payload.clone());
            assert_eq!(content_length(&format!("{base}{path}")), announced, "{path}");
            let app = app_at("0.9.0", &base);
            let update = check(app.handle()).ok().flatten().expect("offered");
            let Err(e) = fetch(&update, n - 1) else { panic!("{path}: one byte over the limit must be refused") };
            assert_eq!(e.kind, "rejected", "{}", e.msg);
            assert!(e.msg.contains("larger than"), "{}", e.msg);
            assert_eq!(fetch(&update, n).ok().expect("exactly the limit is fine"), payload, "{path}");
        }
        // a body that never ends stops at the limit instead of filling the memory
        let (base, _seen, _server) =
            fake_github(latest_at("0.9.1", &sig("payload-0.9.1.sig"), "/endless/Statspad-Setup.exe"), payload);
        assert_eq!(content_length(&format!("{base}/endless/Statspad-Setup.exe")), None);
        let app = app_at("0.9.0", &base);
        let update = check(app.handle()).ok().flatten().expect("offered");
        let Err(e) = fetch(&update, 4 * 1024 * 1024) else { panic!("an endless body must be refused") };
        assert_eq!(e.kind, "rejected", "{}", e.msg);
        assert!(MAX_DOWNLOAD >= 128 * 1024 * 1024 && MAX_DOWNLOAD <= 512 * 1024 * 1024, "room for the ~70 MB installer");
    }

    /// The offered release, with the installer at `path` of a fresh fake server (kept alive by the returned server).
    fn offered_at(path: &str) -> (Update, Arc<tiny_http::Server>, tauri::App<tauri::test::MockRuntime>) {
        let (base, _seen, server) = fake_github(latest_at("0.9.1", &sig("payload-0.9.1.sig"), path), fixture("payload.bin"));
        let app = app_at("0.9.0", &base);
        let update = check(app.handle()).ok().flatten().expect("offered");
        (update, server, app)
    }

    fn short(idle_ms: u64, total_ms: u64) -> Timeouts {
        Timeouts {
            connect: Duration::from_secs(5),
            idle: Duration::from_millis(idle_ms),
            total: Duration::from_millis(total_ms),
        }
    }

    #[test]
    fn a_slow_line_still_downloads_the_update() {
        // the real limits: the check's 60 s total is not the download's; a 70 MB installer at 1 Mbit/s (560 s), and
        // even the largest allowed file at 1 Mbit/s, finish; a line silent for a minute is given up
        assert_eq!(CHECK_TIMEOUT, Duration::from_secs(60));
        assert!(DOWNLOAD_TIMEOUTS.total.as_secs() >= MAX_DOWNLOAD * 8 / 1_000_000, "MAX_DOWNLOAD at 1 Mbit/s");
        assert!(DOWNLOAD_TIMEOUTS.total <= Duration::from_secs(3 * 3600), "but not forever");
        assert!(DOWNLOAD_TIMEOUTS.idle <= Duration::from_secs(120) && DOWNLOAD_TIMEOUTS.connect <= Duration::from_secs(60));
        let src = include_str!("updates.rs");
        let code = src.split("#[cfg(test)]").next().unwrap();
        assert!(!code.contains("update.timeout"), "the download never takes the check's total timeout");

        // a download that takes ~1.6 s while the check's timeout is 0.3 s: it finishes, and verifies
        let (mut update, _server, _app) = offered_at("/slow/Statspad-Setup.exe");
        update.timeout = Some(Duration::from_millis(300));
        let t0 = std::time::Instant::now();
        let bytes = fetch_within(&update, MAX_DOWNLOAD, &short(5000, 30_000)).ok().expect("a slow but steady download");
        assert_eq!(bytes, fixture("payload.bin"));
        assert!(t0.elapsed() > Duration::from_millis(300), "it really took longer than the check's timeout");
    }

    #[test]
    fn a_silent_or_endless_download_is_given_up() {
        // 1 KB, then silence: the idle timeout ends it ("offline": tried again later)
        let (update, _server, _app) = offered_at("/stall/Statspad-Setup.exe");
        let t0 = std::time::Instant::now();
        let Err(e) = fetch_within(&update, MAX_DOWNLOAD, &short(300, 30_000)) else { panic!("a stalled line must end") };
        assert_eq!(e.kind, "offline", "{}", e.msg);
        assert!(t0.elapsed() < Duration::from_millis(2500), "idle, not the 3 s pause: {:?}", t0.elapsed());
        // always a little more, never idle and under the size limit: the total ends it
        let (update, _server, _app) = offered_at("/trickle/Statspad-Setup.exe");
        let t0 = std::time::Instant::now();
        let Err(e) = fetch_within(&update, MAX_DOWNLOAD, &short(2000, 1000)) else { panic!("an endless trickle must end") };
        assert_eq!(e.kind, "offline", "{}", e.msg);
        let took = t0.elapsed();
        assert!(took >= Duration::from_millis(900) && took < Duration::from_millis(1900), "the total: {took:?}");
    }

    #[test]
    fn the_download_is_https_only_outside_loopback_tests() {
        // the rule: plain http only in a test build, and only on loopback; a release build never (cfg!)
        assert!(plain_http_ok(&Url::parse("http://127.0.0.1:9/x.exe").unwrap()));
        assert!(!plain_http_ok(&Url::parse("http://192.0.2.1/x.exe").unwrap()));
        assert!(!plain_http_ok(&Url::parse("http://objects.githubusercontent.com/x.exe").unwrap()));
        let src = include_str!("updates.rs");
        let code = src.split("#[cfg(test)]").next().unwrap();
        assert!(code.contains("cfg!(any(test, feature = \"test-updates\")) && loopback(u)"));
        assert!(code.contains(".https_only(!plain_http_ok(url))"));

        // a redirect back to loopback is followed (test build)
        let (update, _server, _app) = offered_at("/hop/Statspad-Setup.exe");
        assert_eq!(fetch(&update, MAX_DOWNLOAD).ok().expect("followed"), fixture("payload.bin"));
        // a redirect to plain http elsewhere is not (nothing is asked there; 192.0.2.1 is a documentation address)
        let (update, _server, _app) = offered_at("/moved/Statspad-Setup.exe");
        let t0 = std::time::Instant::now();
        let Err(e) = fetch(&update, MAX_DOWNLOAD) else { panic!("a redirect to http must be refused") };
        assert_eq!(e.kind, "rejected", "{}", e.msg);
        assert!(t0.elapsed() < Duration::from_secs(5), "refused, not tried: {:?}", t0.elapsed());
        // and an installer named at a plain http address that isn't loopback isn't asked for at all
        let (mut update, _server, _app) = offered_at("/Statspad-Setup.exe");
        update.download_url = Url::parse("http://192.0.2.1/Statspad-Setup.exe").unwrap();
        let Err(e) = fetch(&update, MAX_DOWNLOAD) else { panic!("http must be refused") };
        assert_eq!(e.kind, "rejected", "{}", e.msg);
        assert!(e.msg.contains("isn't https"), "{}", e.msg);
    }

    #[test]
    fn a_cached_file_is_read_back_only_up_to_the_limit() {
        let dir = std::env::temp_dir().join(format!("statspad-capped-read-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let f = dir.join("0.9.1.verified");
        fs::write(&f, b"0123456789").unwrap();
        assert_eq!(read_capped(&f, 10).as_deref(), Some(&b"0123456789"[..]));
        assert_eq!(read_capped(&f, 9), None);
        assert_eq!(read_capped(&f, 0), None);
        assert_eq!(read_capped(&dir.join("missing.verified"), 10), None);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_release_takes_only_newer_releases_a_dev_build_anything_newer() {
        // (current is a release, offered is a release, offered is newer)
        assert!(offer_ok(true, true, true));
        assert!(!offer_ok(true, false, true), "0.9.0 -> 0.9.1-dev.1: semver says newer, a release build says no");
        assert!(offer_ok(false, true, true) && offer_ok(false, false, true));
        for (a, b) in [(true, true), (true, false), (false, true), (false, false)] {
            assert!(!offer_ok(a, b, false), "never an older or the same version");
        }
    }

    #[test]
    fn e2e_semver_across_dev_and_release_builds() {
        // dev builds see the release as newer; a release never moves to a dev build (offer_ok: semver alone would
        // take 0.9.1-dev.1); same version: nothing
        for (current, offered, newer) in [("0.9.0-dev.3", "0.9.0", true), ("0.9.0-dev.2", "0.9.0-dev.3", true),
                                          ("0.9.0-dev.9", "0.9.0-dev.10", true), ("0.9.0", "0.9.1", true),
                                          ("0.9.0", "0.9.0", false), ("0.9.0", "0.9.0-dev.3", false),
                                          ("0.9.0", "0.9.1-dev.1", false), ("0.9.0-dev.3", "0.9.1-dev.1", true),
                                          ("0.9.1", "0.9.0", false), ("0.10.0", "0.9.9", false)] {
            let (base, _seen, _server) = fake_github(latest_json(offered, &sig("payload-0.9.1.sig")), vec![]);
            let app = app_at(current, &base);
            let found = check(app.handle()).ok().expect("the check answers");
            assert_eq!(found.is_some(), newer, "{current} -> {offered}");
        }
    }

    #[test]
    fn e2e_a_tampered_installer_is_refused() {
        let mut bad = fixture("payload.bin");
        bad[1000] ^= 0x01;
        let (base, _seen, _server) = fake_github(latest_json("0.9.1", &sig("payload-0.9.1.sig")), bad);
        let app = app_at("0.9.0", &base);
        let Err(e) = download(app.handle()) else { panic!("a changed byte must be refused") };
        assert_eq!(e.kind, "rejected", "{}", e.msg);
        assert!(e.msg.contains("signature verification failed"), "{}", e.msg);
    }

    #[test]
    fn each_run_has_its_own_session_number() {
        let (a, da) = engine("sess-a");
        let s = a.state("0.9.0", true, true);
        assert!(s["session"].as_u64().is_some_and(|n| n < (1u64 << 53)));
        assert_eq!(s["session"], a.state("0.9.1", true, true)["session"], "stable within a run");
        std::thread::sleep(Duration::from_millis(2));
        let (b, db) = engine("sess-b");
        assert_ne!(s["session"], b.state("0.9.0", true, true)["session"], "a new run, a new number");
        let _ = (fs::remove_dir_all(&da), fs::remove_dir_all(&db));
    }

    #[test]
    fn e2e_a_bad_signature_is_recorded_for_the_automatic_download_and_the_manual_install() {
        let mut bad = fixture("payload.bin");
        bad[1000] ^= 0x01;
        let (base, _seen, _server) = fake_github(latest_json("0.9.1", &sig("payload-0.9.1.sig")), bad);
        let app = app_at("0.9.0", &base);
        let (e, dir) = engine("badsig");
        let busy = e.begin().unwrap();
        // the automatic round: the check succeeds, the download fails verification; the state says so
        let Err(f) = e.round(&busy, app.handle()) else { panic!("a changed byte must be refused") };
        assert_eq!(f.kind, "rejected");
        let s = e.state("0.9.0", true, true);
        assert_eq!(s["last_error"]["kind"], "rejected", "the refused download is in the state");
        assert_eq!(s["ready"], serde_json::Value::Null);
        // the manual install: the feed check of the same second succeeds, the verification fails after it; the
        // error is the later record (a higher number), so a same-second check can't be taken for a newer one
        let before = s["seq"].as_u64().unwrap();
        let Err(f) = e.confirm(&busy, app.handle()) else { panic!("no install of a refused installer") };
        assert_eq!(f.kind, "rejected");
        let s = e.state("0.9.0", true, true);
        assert_eq!(s["last_error"]["kind"], "rejected");
        assert!(s["seq"].as_u64().unwrap() >= before + 2, "the check, then the failure: two records");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn e2e_a_signature_from_another_key_is_refused() {
        let (base, _seen, _server) = fake_github(latest_json("0.9.1", &sig("payload-otherkey.sig")), fixture("payload.bin"));
        let app = app_at("0.9.0", &base);
        let Err(e) = download(app.handle()) else { panic!("only the built-in key counts") };
        assert_eq!(e.kind, "rejected", "{}", e.msg);
        assert!(e.msg.contains("different key"), "{}", e.msg);
    }

    #[test]
    fn e2e_an_older_signed_installer_cant_pose_as_a_newer_version() {
        // signed for 0.9.0, announced as 0.9.1: requireSignedVersion refuses the replay
        let (base, _seen, _server) = fake_github(latest_json("0.9.1", &sig("payload-0.9.0.sig")), fixture("payload.bin"));
        let app = app_at("0.9.0", &base);
        let Err(e) = download(app.handle()) else { panic!("a replayed signature must be refused") };
        assert_eq!(e.kind, "rejected", "{}", e.msg);
        assert!(e.msg.contains("signed for version 0.9.0"), "{}", e.msg);
    }

    #[test]
    fn e2e_garbage_in_place_of_a_signature_is_refused() {
        let (base, _seen, _server) = fake_github(latest_json("0.9.1", "bm90IGEgc2lnbmF0dXJl"), fixture("payload.bin"));
        let app = app_at("0.9.0", &base);
        assert!(download(app.handle()).is_err());
    }

    #[test]
    fn e2e_a_test_identity_never_asks_for_a_release() {
        let (base, seen, _server) = fake_github(latest_json("0.9.1", &sig("payload-0.9.1.sig")), fixture("payload.bin"));
        let mut ctx = ctx_at("0.9.0", &base);
        no_endpoints(&mut ctx);
        let app = app_from(ctx);
        assert!(check(app.handle()).is_err(), "no address, no update");
        assert!(seen.lock().unwrap().is_empty(), "nothing was asked: {:?}", seen.lock().unwrap());
    }

    // ---------- the tray's update state (Engine) against the fake release ----------

    fn engine(name: &str) -> (Engine, PathBuf) {
        let dir = std::env::temp_dir().join(format!("statspad-engine-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        (Engine::new(dir.clone()), dir)
    }

    fn installers_asked(seen: &Arc<Mutex<Vec<Seen>>>) -> usize {
        seen.lock().unwrap().iter().filter(|s| s.url == "/Statspad-Setup.exe").count()
    }

    #[test]
    fn e2e_a_verified_update_waits_on_disk_not_in_memory() {
        let (base, seen, _server) = fake_github(latest_json("0.9.1", &sig("payload-0.9.1.sig")), fixture("payload.bin"));
        let app = app_at("0.9.0", &base);
        let (e, dir) = engine("disk");
        let busy = e.begin().unwrap();
        let o = e.round(&busy, app.handle()).ok().expect("a round");
        assert_eq!((o.ready.as_deref(), o.dropped), (Some("0.9.1"), None));
        assert_eq!(fs::read(dir.join("0.9.1.verified")).unwrap(), fixture("payload.bin"));
        // a second round: same release, nothing downloaded again
        let o = e.round(&busy, app.handle()).ok().unwrap();
        assert_eq!(o.ready.as_deref(), Some("0.9.1"));
        assert_eq!(installers_asked(&seen), 1);
        // a new start removes what an earlier run left (its release isn't known any more)
        drop(Engine::new(dir.clone()));
        assert!(!dir.join("0.9.1.verified").exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn e2e_a_waiting_update_still_offered_installs_its_verified_file_after_asking_the_feed() {
        let (base, seen, _server) = fake_github(latest_json("0.9.1", &sig("payload-0.9.1.sig")), fixture("payload.bin"));
        let app = app_at("0.9.0", &base);
        let (e, dir) = engine("same");
        let busy = e.begin().unwrap();
        e.round(&busy, app.handle()).ok().unwrap();
        let n = seen.lock().unwrap().len();
        let (update, bytes) = e.confirm(&busy, app.handle()).ok().expect("still offered");
        assert_eq!((update.version.as_str(), bytes == fixture("payload.bin")), ("0.9.1", true));
        let after: Vec<_> = seen.lock().unwrap()[n..].iter().map(|s| s.url.clone()).collect();
        assert_eq!(after, ["/latest.json"], "the feed asked again; the waiting file used, not downloaded again");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn e2e_a_pulled_release_with_no_replacement_never_installs() {
        let (base, seen, _server, feed) =
            fake_github_live(latest_json("0.9.1", &sig("payload-0.9.1.sig")), fixture("payload.bin"));
        let app = app_at("0.9.0", &base);
        let (e, dir) = engine("pulled");
        let busy = e.begin().unwrap();
        e.round(&busy, app.handle()).ok().unwrap();
        // rolled back: "latest" is the release before it again (docs/releasing.md, "Roll back")
        *feed.lock().unwrap() = latest_json("0.9.0", &sig("payload-0.9.0.sig"));
        let Err(f) = e.confirm(&busy, app.handle()) else { panic!("a pulled release must not install") };
        assert_eq!(f.kind, "current", "{}", f.msg);
        assert!(f.msg.contains("no longer offered"), "{}", f.msg);
        assert_eq!(e.ready_version(), None);
        assert!(!dir.join("0.9.1.verified").exists(), "its file is gone too");
        assert_eq!(installers_asked(&seen), 1, "nothing else downloaded");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn e2e_a_pulled_release_with_a_replacement_installs_the_replacement() {
        let (base, seen, _server, feed) =
            fake_github_live(latest_json("0.9.0", &sig("payload-0.9.0.sig")), fixture("payload.bin"));
        let app = app_at("0.8.0", &base);
        let (e, dir) = engine("replaced");
        let busy = e.begin().unwrap();
        assert_eq!(e.round(&busy, app.handle()).ok().unwrap().ready.as_deref(), Some("0.9.0"));
        *feed.lock().unwrap() = latest_json("0.9.1", &sig("payload-0.9.1.sig"));
        let (update, bytes) = e.confirm(&busy, app.handle()).ok().expect("the replacement");
        assert_eq!(update.version, "0.9.1");
        assert!(update.verify(&bytes).is_ok());
        assert!(!dir.join("0.9.0.verified").exists(), "the pulled one is dropped");
        assert_eq!(installers_asked(&seen), 2, "the replacement was downloaded and verified");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn e2e_a_broken_or_missing_feed_installs_nothing_and_keeps_the_waiting_update() {
        let (base, seen, _server, feed) =
            fake_github_live(latest_json("0.9.1", &sig("payload-0.9.1.sig")), fixture("payload.bin"));
        let app = app_at("0.9.0", &base);
        let (e, dir) = engine("broken");
        let busy = e.begin().unwrap();
        e.round(&busy, app.handle()).ok().unwrap();
        // a body that isn't JSON fails in the HTTP client's decoding step, so it reads as "offline" (try again
        // later); a missing file (404) is "none", no release; what matters is that neither installs anything
        for (body, kind) in [("{ not json", "offline"), ("", "none")] {
            *feed.lock().unwrap() = body.to_string();
            let Err(f) = e.confirm(&busy, app.handle()) else { panic!("no confirmed offer, no install: {body:?}") };
            assert_eq!(f.kind, kind, "{}", f.msg);
            assert!(f.msg.starts_with("couldn't confirm the update"), "{}", f.msg);
            assert_eq!(e.ready_version().as_deref(), Some("0.9.1"), "kept: confirmed again at the next click");
            assert_eq!(e.state("0.9.0", true, true)["last_error"]["kind"], kind);
        }
        assert_eq!(installers_asked(&seen), 1);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_new_state_clears_leftover_part_files_but_not_other_files() {
        let dir = std::env::temp_dir().join(format!("statspad-engine-part-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        for f in ["0.9.1.part", "0.9.0.verified", "notes.txt"] {
            fs::write(dir.join(f), b"x").unwrap();
        }
        let _e = Engine::new(dir.clone());
        assert!(!dir.join("0.9.1.part").exists());
        assert!(!dir.join("0.9.0.verified").exists());
        assert!(dir.join("notes.txt").exists(), "only our own file kinds are removed");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn e2e_a_changed_waiting_file_is_downloaded_again_not_installed() {
        let (base, seen, _server) = fake_github(latest_json("0.9.1", &sig("payload-0.9.1.sig")), fixture("payload.bin"));
        let app = app_at("0.9.0", &base);
        let (e, dir) = engine("swapped");
        let busy = e.begin().unwrap();
        e.round(&busy, app.handle()).ok().unwrap();
        fs::write(dir.join("0.9.1.verified"), b"someone else's program").unwrap();
        let (_, bytes) = e.confirm(&busy, app.handle()).ok().unwrap();
        assert_eq!(bytes, fixture("payload.bin"), "the swapped file failed verification; a fresh download replaced it");
        assert_eq!(installers_asked(&seen), 2);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn e2e_a_waiting_file_over_the_size_limit_is_not_read_back() {
        let (base, seen, _server) = fake_github(latest_json("0.9.1", &sig("payload-0.9.1.sig")), fixture("payload.bin"));
        let app = app_at("0.9.0", &base);
        let (mut e, dir) = engine("oversize");
        e.round(&e.begin().unwrap(), app.handle()).ok().expect("a round");
        assert_eq!(e.ready_version().as_deref(), Some("0.9.1"));
        // the waiting file is valid and signed, but now over the limit: it is dropped, not read and installed
        e.cap = fixture("payload.bin").len() as u64 - 1;
        let busy = e.begin().unwrap();
        let Err(f) = e.confirm(&busy, app.handle()) else { panic!("a file over the limit must not be read back") };
        assert_eq!(f.kind, "rejected", "{}", f.msg);
        assert!(f.msg.contains("larger than"), "the fresh download hit the same limit: {}", f.msg);
        assert_eq!(e.ready_version(), None);
        assert!(!dir.join("0.9.1.verified").exists());
        assert_eq!(installers_asked(&seen), 2);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn e2e_every_check_is_recorded_an_error_then_a_success_clears_it() {
        let (base, _seen, _server, feed) = fake_github_live(String::new(), fixture("payload.bin"));
        let app = app_at("0.9.1", &base);
        let (e, dir) = engine("record");
        let busy = e.begin().unwrap();
        assert!(e.check(&busy, app.handle()).is_err());
        let s = e.state("0.9.1", true, true);
        assert_eq!(s["last_error"]["kind"], "none", "a feed that answers 404 has no release yet: calm, not an error");
        let first = s["last_check"].as_u64().unwrap();
        *feed.lock().unwrap() = latest_json("0.9.1", &sig("payload-0.9.1.sig"));
        let (found, _) = e.check(&busy, app.handle()).ok().unwrap();
        assert!(found.is_none());
        let s = e.state("0.9.1", true, true);
        assert_eq!(s["last_error"], serde_json::Value::Null, "the success clears the old error");
        assert!(s["last_check"].as_u64().unwrap() >= first);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn one_operation_at_a_time_and_a_busy_round_comes_back_soon() {
        let (e, dir) = engine("busy");
        let first = e.begin().expect("free");
        assert!(e.begin().is_none(), "a second operation waits for the first");
        let moved = std::thread::spawn(move || drop(first)); // the one-click install's guard moves to its thread
        moved.join().unwrap();
        assert!(e.begin().is_some(), "free again once the first ends");
        assert_eq!(wait_after(true, 0), BUSY_RETRY);
        assert_eq!(wait_after(true, 5), BUSY_RETRY, "busy is not a failure");
        assert!(BUSY_RETRY <= Duration::from_secs(5 * 60));
        assert_eq!(wait_after(false, 0), CHECK_EVERY);
        assert_eq!(wait_after(false, 1), RETRY_FIRST);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn e2e_a_feed_with_no_release_404_is_none_a_calm_answer() {
        let (base, _seen, _server, _feed) = fake_github_live(String::new(), fixture("payload.bin")); // /latest.json: 404
        let app = app_at("0.9.0", &base);
        let Err(e) = check(app.handle()) else { panic!("a 404 feed offers nothing") };
        assert_eq!(e.kind, "none", "{}", e.msg);
    }

    #[test]
    fn failure_tells_no_release_and_no_network_from_a_real_rejection() {
        assert_eq!(failure(Error::ReleaseNotFound).kind, "none");
        assert_eq!(failure(Error::Network("timed out".into())).kind, "offline");
        assert_eq!(failure(Error::Io(std::io::Error::new(std::io::ErrorKind::TimedOut, "slow"))).kind, "offline");
        assert_eq!(failure(Error::EmptyEndpoints).kind, "rejected");
        assert_eq!(failure(Error::InsecureTransportProtocol).kind, "rejected");
    }

    #[test]
    fn e2e_an_unreachable_release_is_offline_not_rejected() {
        let app = app_at("0.9.0", "http://127.0.0.1:9"); // the discard port: nothing serves it
        let Err(e) = check(app.handle()) else { panic!("nothing listens on port 9") };
        assert_eq!(e.kind, "offline", "{}", e.msg);
    }
}
