//! The Python server (the PyInstaller build in `server/` next to this app), started and watched by the tray app.
//!
//! * It runs `server/statspad(.exe) run` with no console window, its output going to the rotating log
//!   `logs/statspad.log` in the data folder (1 MB x 4, the same as `statspad supervise`).
//! * Its stdin is a pipe from us. Closing it is the polite stop: the server sees end-of-file and shuts down
//!   (statspad/shell.py). If this app dies, the pipe closes too, so the server never outlives it.
//! * On Windows it also sits in a job object that ends it when this app's process ends, however that happens.
//! * If it exits on its own, it starts again after 2 s, doubling up to 60 s (back to 2 s after a minute's uptime).
//! * `stop` closes stdin, waits, and only then kills it, through our own child handle (never by name or PID).

use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const LOG_MAX: u64 = 1_000_000;
const LOG_KEEP: u32 = 3;
const BACKOFF_FIRST: u64 = 2;
const BACKOFF_MAX: u64 = 60;
const HEALTHY_AFTER: Duration = Duration::from_secs(60);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Event {
    Started,
    Exited,
    Stopped,
}

/// Each event carries the generation it belongs to (see `generation()`): a listener ignores events from an
/// earlier generation, such as the Stopped of a server that a later Start has already replaced.
pub type OnEvent = Arc<dyn Fn(Event, u64) + Send + Sync>;

struct Inner {
    child: Option<Child>,
    stdin: Option<ChildStdin>,
    want: bool,
    generation: u64,
}

/// Lifecycle rule: a server process is only ever spawned while `ops` is held, and `stop` holds `ops` until the old
/// process has exited. So Stop then Start never has two servers at once: the new one starts after the old one is
/// gone. `start` itself never waits (the tray calls it on the UI thread); its supervise thread does.
#[derive(Clone)]
pub struct Sidecar {
    exe: PathBuf,
    args: Vec<String>,
    workdir: PathBuf,
    env: Vec<(String, String)>,
    log: Arc<Mutex<Log>>,
    inner: Arc<Mutex<Inner>>,
    ops: Arc<Mutex<()>>,
    on_event: OnEvent,
    #[cfg(windows)]
    job: Option<Arc<job::Job>>,
}

impl Sidecar {
    pub fn new(exe: PathBuf, workdir: PathBuf, env: Vec<(String, String)>, log: PathBuf, on_event: OnEvent) -> Self {
        Self::with_args(exe, vec!["run".into()], workdir, env, log, on_event)
    }

    fn with_args(exe: PathBuf, args: Vec<String>, workdir: PathBuf, env: Vec<(String, String)>, log: PathBuf,
                 on_event: OnEvent) -> Self {
        let s = Sidecar {
            exe,
            args,
            workdir,
            env,
            log: Arc::new(Mutex::new(Log::new(log))),
            inner: Arc::new(Mutex::new(Inner { child: None, stdin: None, want: false, generation: 0 })),
            ops: Arc::new(Mutex::new(())),
            on_event,
            #[cfg(windows)]
            job: job::Job::new().map(Arc::new),
        };
        #[cfg(windows)]
        if s.job.is_none() {
            s.note("couldn't create the app's job object; the server still stops when the app quits normally");
        }
        s
    }

    /// The current generation: every start and stop moves it on. Events tagged with another one are stale.
    pub fn generation(&self) -> u64 {
        self.inner.lock().unwrap().generation
    }

    /// The PID of the server process running now, if any (the server's hello names its PID).
    pub fn pid(&self) -> Option<u32> {
        self.inner.lock().unwrap().child.as_ref().map(Child::id)
    }

    pub fn note(&self, line: &str) {
        self.log.lock().unwrap().line(&format!("[app] {line}"));
    }

    /// True while it should run (started and not stopped), whether or not the process is up at this moment.
    pub fn wanted(&self) -> bool {
        self.inner.lock().unwrap().want
    }

    pub fn start(&self) {
        let generation = {
            let mut i = self.inner.lock().unwrap();
            if i.want {
                return;
            }
            i.want = true;
            i.generation += 1;
            i.generation
        };
        let me = self.clone();
        thread::spawn(move || me.supervise(generation));
    }

    /// A stand-in for a synchronous UI call made from an event: another thread takes both locks and the caller
    /// waits for it, as the tray's menu setter waits for the main thread. False if that would deadlock.
    #[cfg(test)]
    fn other_thread_can_lock(&self) -> bool {
        let (ops, inner) = (self.ops.clone(), self.inner.clone());
        let (tx, rx) = std::sync::mpsc::channel();
        thread::spawn(move || {
            let _o = ops.lock().unwrap();
            let _i = inner.lock().unwrap();
            let _ = tx.send(());
        });
        rx.recv_timeout(Duration::from_secs(3)).is_ok()
    }

    fn current(&self, generation: u64) -> bool {
        let i = self.inner.lock().unwrap();
        i.want && i.generation == generation
    }

    fn supervise(&self, generation: u64) {
        let mut delay = BACKOFF_FIRST;
        loop {
            let t0 = Instant::now();
            let started = {
                // spawn and register under `ops`: a stop() in progress finishes (its process has exited) first,
                // and a stop() that comes later finds this process registered
                let _op = self.ops.lock().unwrap();
                if !self.current(generation) {
                    return;
                }
                self.spawn().map(|mut child| {
                    let pid = child.id();
                    let stdin = child.stdin.take();
                    for out in [child.stdout.take().map(|s| Box::new(s) as Box<dyn Read + Send>),
                                child.stderr.take().map(|s| Box::new(s) as Box<dyn Read + Send>)].into_iter().flatten() {
                        let log = self.log.clone();
                        thread::spawn(move || pump(out, log));
                    }
                    let mut i = self.inner.lock().unwrap();
                    i.child = Some(child);
                    i.stdin = stdin;
                    pid
                })
            };
            match started {
                Ok(pid) => {
                    self.note(&format!("server started (pid {pid})"));
                    (self.on_event)(Event::Started, generation);
                    // watch it until it exits, or until stop() takes it
                    loop {
                        thread::sleep(Duration::from_millis(250));
                        let mut i = self.inner.lock().unwrap();
                        if i.generation != generation {
                            return; // stop() took it (a later start's process is not ours to watch)
                        }
                        let Some(c) = i.child.as_mut().filter(|c| c.id() == pid) else { return };
                        match c.try_wait() {
                            Ok(None) => continue,
                            Ok(Some(status)) => {
                                i.child = None;
                                i.stdin = None;
                                drop(i);
                                self.note(&format!("server exited ({status})"));
                                break;
                            }
                            Err(e) => {
                                // can't watch it: end it before a new one starts, never two at once
                                let (child, stdin) = (i.child.take(), i.stdin.take());
                                drop(i);
                                drop(stdin);
                                self.note(&format!("couldn't watch the server: {e}"));
                                if let Some(child) = child {
                                    let _op = self.ops.lock().unwrap();
                                    end(child, Duration::from_secs(10));
                                }
                                break;
                            }
                        }
                    }
                }
                Err(e) => self.note(&format!("couldn't start {}: {e}", self.exe.display())),
            }
            if !self.current(generation) {
                return;
            }
            (self.on_event)(Event::Exited, generation);
            delay = if t0.elapsed() > HEALTHY_AFTER { BACKOFF_FIRST } else { (delay * 2).min(BACKOFF_MAX) };
            let until = Instant::now() + Duration::from_secs(delay);
            while Instant::now() < until {
                if !self.current(generation) {
                    return;
                }
                thread::sleep(Duration::from_millis(200));
            }
        }
    }

    fn spawn(&self) -> std::io::Result<Child> {
        fs::create_dir_all(&self.workdir)?;
        let mut cmd = Command::new(&self.exe);
        cmd.args(&self.args)
            .current_dir(&self.workdir)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        for (k, v) in &self.env {
            cmd.env(k, v);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(job::CREATE_NO_WINDOW);
        }
        let child = cmd.spawn()?;
        #[cfg(windows)]
        if let Some(job) = &self.job {
            if !job.add(&child) {
                self.note("couldn't put the server in the app's job object; it still stops when the app does");
            }
        }
        Ok(child)
    }

    /// Stop it and wait: close stdin (the server shuts down by itself), and kill it through our own handle only if
    /// it is still running after `grace`. Returns once the process has exited. Holds `ops` until then, so no new
    /// server is spawned (by a Start pressed meanwhile) until this one is gone.
    ///
    /// No event is ever delivered while `ops` or `inner` is held: the callback may wait on the UI thread (the tray
    /// menu), and the UI thread may itself be waiting for `ops` (Start, or the app's exit). Holding a lock across the
    /// callback deadlocked the tray once.
    pub fn stop(&self, grace: Duration) {
        let op = self.ops.lock().unwrap();
        let (child, stdin, was, generation) = {
            let mut i = self.inner.lock().unwrap();
            let was = i.want;
            i.want = false;
            i.generation += 1;
            (i.child.take(), i.stdin.take(), was, i.generation)
        };
        drop(stdin);
        if let Some(child) = child {
            let how = end(child, grace);
            self.note(how);
        }
        drop(op);
        if was {
            (self.on_event)(Event::Stopped, generation);
        }
    }
}

/// Wait up to `grace` for a child whose stdin is closed, then kill it. What happened, for the log.
fn end(mut child: Child, grace: Duration) -> &'static str {
    let until = Instant::now() + grace;
    while Instant::now() < until {
        if let Ok(Some(_)) = child.try_wait() {
            return "server stopped";
        }
        thread::sleep(Duration::from_millis(100));
    }
    let _ = child.kill();
    let _ = child.wait();
    "server didn't stop within the grace period; ended it"
}

fn pump(out: Box<dyn Read + Send>, log: Arc<Mutex<Log>>) {
    let mut r = BufReader::new(out);
    let mut buf = Vec::new();
    loop {
        buf.clear();
        match r.read_until(b'\n', &mut buf) {
            Ok(0) | Err(_) => return,
            Ok(_) => {
                let line = String::from_utf8_lossy(&buf);
                log.lock().unwrap().line(line.trim_end());
            }
        }
    }
}

/// logs/statspad.log, rotated at 1 MB to .1 .. .3.
pub struct Log {
    path: PathBuf,
    file: Option<File>,
}

impl Log {
    pub fn new(path: PathBuf) -> Self {
        Log { path, file: None }
    }

    pub fn line(&mut self, text: &str) {
        if self.file.is_none() {
            if let Some(dir) = self.path.parent() {
                let _ = fs::create_dir_all(dir);
            }
            self.file = OpenOptions::new().create(true).append(true).open(&self.path).ok();
        }
        let Some(f) = self.file.as_mut() else { return };
        let _ = writeln!(f, "{} {}", stamp(SystemTime::now()), text);
        if f.metadata().map(|m| m.len() > LOG_MAX).unwrap_or(false) {
            self.file = None;
            rotate(&self.path, LOG_KEEP);
        }
    }
}

fn rotate(path: &Path, keep: u32) {
    let name = |n: u32| PathBuf::from(format!("{}.{n}", path.display()));
    let _ = fs::remove_file(name(keep));
    for n in (1..keep).rev() {
        let _ = fs::rename(name(n), name(n + 1));
    }
    let _ = fs::rename(path, name(1));
}

/// "2026-12-08 14:03:09" (UTC), without a date crate.
pub fn stamp(t: SystemTime) -> String {
    let secs = t.duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0) as i64;
    let (days, rem) = (secs.div_euclid(86_400), secs.rem_euclid(86_400));
    // civil_from_days (Howard Hinnant)
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + i64::from(m <= 2);
    format!("{y:04}-{m:02}-{d:02} {:02}:{:02}:{:02}Z", rem / 3600, rem % 3600 / 60, rem % 60)
}

#[cfg(windows)]
mod job {
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_BREAKAWAY_OK, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    pub const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    /// A job object that ends its processes when this app ends (the handle closes with our process). BREAKAWAY_OK:
    /// a program the server starts on purpose with CREATE_BREAKAWAY_FROM_JOB may outlive it.
    pub struct Job(HANDLE);

    // The handle is only used through thread-safe Win32 calls.
    unsafe impl Send for Job {}
    unsafe impl Sync for Job {}

    impl Job {
        pub fn new() -> Option<Job> {
            // SAFETY: plain Win32 calls with a zeroed, correctly sized structure; the handle is checked.
            unsafe {
                let h = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if h.is_null() {
                    return None;
                }
                let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
                info.BasicLimitInformation.LimitFlags =
                    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
                let ok = SetInformationJobObject(
                    h,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const core::ffi::c_void,
                    std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                );
                if ok == 0 {
                    CloseHandle(h);
                    return None;
                }
                Some(Job(h))
            }
        }

        pub fn add(&self, child: &Child) -> bool {
            // SAFETY: both handles are valid for the duration of the call.
            unsafe { AssignProcessToJobObject(self.0, child.as_raw_handle() as HANDLE) != 0 }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stamp_is_utc_civil_time() {
        assert_eq!(stamp(UNIX_EPOCH), "1970-01-01 00:00:00Z");
        assert_eq!(stamp(UNIX_EPOCH + Duration::from_secs(1_796_738_589)), "2026-12-08 14:03:09Z");
        assert_eq!(stamp(UNIX_EPOCH + Duration::from_secs(951_782_400)), "2000-02-29 00:00:00Z");
    }

    /// A disposable child that ignores the stdin pipe closing, so stop() must wait out the grace and kill it.
    fn sleeper() -> (PathBuf, Vec<String>) {
        if cfg!(windows) {
            let root = std::env::var_os("SystemRoot").map(PathBuf::from).unwrap_or_else(|| "C:\\Windows".into());
            (root.join("System32").join("PING.EXE"), ["-n", "30", "127.0.0.1"].map(String::from).to_vec())
        } else {
            (PathBuf::from("sleep"), vec!["30".into()])
        }
    }

    fn wait_until(what: &str, mut f: impl FnMut() -> bool) {
        let until = Instant::now() + Duration::from_secs(10);
        while !f() {
            assert!(Instant::now() < until, "timed out waiting for {what}");
            thread::sleep(Duration::from_millis(20));
        }
    }

    #[test]
    fn stop_then_start_never_runs_two_children_and_old_events_are_stale() {
        type Seen = Arc<Mutex<Vec<(Event, u64, Instant)>>>;
        let seen: Seen = Arc::new(Mutex::new(Vec::new()));
        let s2 = seen.clone();
        let on_event: OnEvent = Arc::new(move |e, g| s2.lock().unwrap().push((e, g, Instant::now())));
        let dir = std::env::temp_dir().join(format!("statspad-sidecar-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let (exe, args) = sleeper();
        let sc = Sidecar::with_args(exe, args, dir.clone(), vec![], dir.join("test.log"), on_event);
        let started = |n: usize| seen.lock().unwrap().iter().filter(|(e, _, _)| *e == Event::Started).count() >= n;

        sc.start();
        wait_until("the first child", || started(1));
        let first = sc.pid().expect("the first child is registered");

        // Stop (it waits out the grace: the child ignores stdin), and press Start while it is still stopping
        let grace = Duration::from_millis(1500);
        let stopper = {
            let sc = sc.clone();
            thread::spawn(move || {
                sc.stop(grace);
                Instant::now()
            })
        };
        wait_until("stop to begin", || !sc.wanted());
        let t = Instant::now();
        sc.start();
        assert!(t.elapsed() < Duration::from_millis(200), "start() never waits (the tray calls it on the UI thread)");
        let stop_returned = stopper.join().unwrap();
        wait_until("the second child", || started(2));
        let second = sc.pid().expect("the second child is registered");
        assert_ne!(first, second);

        let events = seen.lock().unwrap().clone();
        let starts: Vec<_> = events.iter().filter(|(e, _, _)| *e == Event::Started).collect();
        assert!(starts[1].2 >= stop_returned, "the second child started only after the first had exited");
        let (_, stopped_gen, _) = *events.iter().find(|(e, _, _)| *e == Event::Stopped).unwrap();
        let now = sc.generation();
        assert_eq!(starts[1].1, now, "the new child's events are current");
        assert_ne!(stopped_gen, now, "the old Stopped is stale and must be ignored");
        assert_ne!(starts[0].1, now);

        sc.stop(Duration::from_millis(100));
        assert!(sc.pid().is_none());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn no_lock_is_held_while_an_event_is_delivered() {
        // the tray's handler waits on the main thread, which may be waiting for `ops` (Start, the app's exit):
        // each event's handler here waits on another thread that takes both locks, and must never time out
        type Seen = Arc<Mutex<Vec<(Event, bool)>>>;
        let seen: Seen = Arc::new(Mutex::new(Vec::new()));
        let slot: Arc<Mutex<Option<Sidecar>>> = Arc::new(Mutex::new(None));
        let (s2, slot2) = (seen.clone(), slot.clone());
        let on_event: OnEvent = Arc::new(move |e, _| {
            let sc = slot2.lock().unwrap().clone().expect("set before start");
            let free = sc.other_thread_can_lock();
            s2.lock().unwrap().push((e, free));
        });
        let dir = std::env::temp_dir().join(format!("statspad-sidecar-locks-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        // a child that exits at once: Started, then Exited
        let (exe, mut args) = sleeper();
        if cfg!(windows) {
            args[1] = "1".into();
        } else {
            args[0] = "0".into();
        }
        let sc = Sidecar::with_args(exe, args, dir.clone(), vec![], dir.join("test.log"), on_event);
        *slot.lock().unwrap() = Some(sc.clone());
        let has = |want: Event| seen.lock().unwrap().iter().any(|(e, _)| *e == want);

        sc.start();
        wait_until("Exited", || has(Event::Exited));
        sc.stop(Duration::from_millis(500));
        assert!(has(Event::Stopped), "stop() delivered Stopped");

        let events = seen.lock().unwrap().clone();
        assert!(has(Event::Started));
        for (e, free) in &events {
            assert!(free, "{e:?} was delivered while a supervisor lock was held");
        }
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn log_rotates_and_keeps_three() {
        let dir = std::env::temp_dir().join(format!("statspad-log-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let path = dir.join("statspad.log");
        let mut log = Log::new(path.clone());
        let chunk = "x".repeat(10_000);
        for _ in 0..500 {
            log.line(&chunk); // ~5 MB: rotates four or five times
        }
        assert!(path.with_extension("log.1").exists());
        assert!(path.with_extension("log.3").exists());
        assert!(!path.with_extension("log.4").exists());
        assert!(fs::metadata(path.with_extension("log.1")).unwrap().len() <= LOG_MAX + 20_000);
        let _ = fs::remove_dir_all(&dir);
    }
}
