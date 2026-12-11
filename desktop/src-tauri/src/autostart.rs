//! "Start at sign-in": the one autostart mechanism of the installed app. It starts this tray app (never the bare
//! server) with `--hidden`, so no page opens at sign-in.
//!
//! Windows: the value "Statspad" under HKCU\Software\Microsoft\Windows\CurrentVersion\Run (the uninstaller removes
//! it). macOS: the LaunchAgent ~/Library/LaunchAgents/Statspad.plist. The tray menu, the setup page (through the
//! server and `statspad-app --autostart`), `statspad autostart on|off` and the installer all use this.

use auto_launch::{AutoLaunch, AutoLaunchBuilder};

pub const NAME: &str = "Statspad";
pub const ARG: &str = "--hidden";

/// Set once at start by a local test identity (main.rs, "Statspad Dev"): it never starts at sign-in, because the
/// entry's name is the real app's ("Statspad") and changing it would change the real app's autostart.
static FORBIDDEN: std::sync::OnceLock<()> = std::sync::OnceLock::new();

pub fn forbid() {
    let _ = FORBIDDEN.set(());
}

pub fn forbidden() -> bool {
    FORBIDDEN.get().is_some()
}

fn entry() -> Result<AutoLaunch, String> {
    let exe = std::env::current_exe().map_err(|e| format!("couldn't find this program: {e}"))?;
    let mut b = AutoLaunchBuilder::new();
    b.set_app_name(NAME).set_app_path(&exe.display().to_string()).set_args(&[ARG]);
    #[cfg(windows)]
    b.set_windows_enable_mode(auto_launch::WindowsEnableMode::CurrentUser);
    #[cfg(target_os = "macos")]
    b.set_macos_launch_mode(auto_launch::MacOSLaunchMode::LaunchAgent);
    b.build().map_err(|e| e.to_string())
}

/// A Mac copy running from a mounted disk image or from Gatekeeper's randomized "AppTranslocation" folder has a
/// path that disappears: a login item pointing there would never start.
fn not_installed(exe: &std::path::Path) -> bool {
    let p = exe.to_string_lossy();
    p.starts_with("/Volumes/") || p.contains("AppTranslocation")
}

pub fn get() -> Result<bool, String> {
    if FORBIDDEN.get().is_some() {
        return Ok(false);
    }
    entry()?.is_enabled().map_err(|e| e.to_string())
}

/// Turn it on or off, then read it back: Ok only when the state is what was asked for.
pub fn set(on: bool) -> Result<(), String> {
    if FORBIDDEN.get().is_some() {
        return Err("a test build never changes Start at sign-in (it belongs to the installed Statspad)".into());
    }
    if on && cfg!(target_os = "macos") {
        if let Ok(exe) = std::env::current_exe() {
            if not_installed(&exe) {
                return Err("Move Statspad to Applications first, then turn on Start at sign-in.".into());
            }
        }
    }
    let e = entry()?;
    if on {
        e.enable().map_err(|e| e.to_string())?;
    } else {
        match e.disable() {
            Ok(()) => {}
            Err(auto_launch::Error::Io(err)) if err.kind() == std::io::ErrorKind::NotFound => {}
            Err(err) => return Err(err.to_string()),
        }
    }
    match e.is_enabled() {
        Ok(now) if now == on => Ok(()),
        Ok(_) => Err(format!("autostart is still {}", if on { "off" } else { "on" })),
        Err(err) => Err(err.to_string()),
    }
}

#[cfg(test)]
mod tests {
    use super::not_installed;
    use std::path::Path;

    #[test]
    fn a_disk_image_or_translocated_copy_is_not_installed() {
        assert!(not_installed(Path::new("/Volumes/Statspad/Statspad.app/Contents/MacOS/statspad-app")));
        assert!(not_installed(Path::new("/private/var/folders/x/AppTranslocation/ABC/d/Statspad.app/Contents/MacOS/statspad-app")));
        assert!(!not_installed(Path::new("/Applications/Statspad.app/Contents/MacOS/statspad-app")));
        assert!(!not_installed(Path::new("/Users/me/Applications/Statspad.app/Contents/MacOS/statspad-app")));
    }
}
