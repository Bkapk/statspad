# Device test on a Mac

A hand test with a Mac as the PC, for what the automatic tests can't reach: macOS permissions, the menu bar app,
AppleScript players, Quartz input and the login keychain. It takes about 30 minutes and needs a Mac and one screen
(a tablet or a phone). The general checklist is [device-test.md](device-test.md); this page replaces its Stage M.

## How to read a step

Each step is one check with one box:

**M.4 ☐ Media controls**
- Do: what you do.
- Expect: what you should see. Mark the box ✓ when you see it.
- If not: mark the box ✗ and write down what this line asks for. Then go on to the next step.

When you report, use the step number, like M.8. A photo of the screen is always welcome.

## What to send at the end

Send your results as a **Device report** issue: the ✓/✗ list, your notes, and this block filled in:

    Mac: model ___   macOS version ___   chip (Apple or Intel) ___
    Screen: model ___   iOS / Android version ___
    Statspad version (in the .dmg file name) ___

## Before you start (2 minutes)

- The Mac and the screen are on the **same home Wi-Fi**.
- Statspad is **not** installed yet. If it is, quit it (menu bar icon → *Quit Statspad*), drag it from Applications
  to the Bin and delete `~/Library/Application Support/Statspad`, so you start clean.
- **Opening a terminal** (some steps need one): press ⌘ Space, type `Terminal`, press Enter.

> **Installing from source instead of the `.dmg`?** Then macOS gives its permissions to the Python that runs
> Statspad, not to Statspad. Use that Python for nothing else (see [install.md](install.md#macos)).

---

## Install and set up

**M.1 ☐ Install**
- Do: open the `.dmg` and drag Statspad into Applications.
- Expect: it copies in a few seconds.
- If not: the message shown.

**M.2 ☐ First launch**
- Do: in Finder → Applications, open Statspad.
- Expect: the Statspad window opens with setup, and the Statspad icon appears in the menu bar. If macOS says
  *Apple could not verify "Statspad"…*: click *Done*, open System Settings → Privacy & Security, scroll down, click
  *Open Anyway*, and confirm. If macOS asks to allow incoming connections: *Allow*.
- If not: the exact text of each message.

**M.3 ☐ Setup and pairing**
- Do: follow [device-test.md](device-test.md) Stage 1A from step 1.2 to 1.8 (setup, pairing, the first screen).
  The setup page shows Macros, Windows and Clipboard greyed with "Not on macOS yet": skip 1.13, 1.20 and 1.21, and
  skip 1.22 in Stage 1B.
- Expect: as written there.
- If not: the step number and what happened.

**M.4 ☐ Menu bar menu**
- Do: click the Statspad icon in the menu bar.
- Expect: the same items as the Windows tray menu, including *Start at sign-in* (ticked), *Check for updates*,
  *Check for updates automatically* (ticked) and *Quit Statspad*. There is no Dock icon.
- If not: the items you see.

## The Mac's own features

**M.5 ☐ System**
- Do: look at the System tile.
- Expect: CPU, memory, network and disks change every second. There's no GPU line.
- If not: what's missing.

**M.6 ☐ Laptop battery** (MacBook only)
- Do: look at the battery tile's *This PC* row, then plug the charger in or out.
- Expect: the Mac's battery level, and the charging state follows within a minute. On a desktop Mac, setup shows
  Battery greyed with "This Mac has no battery".
- If not: what the row shows, and the output of `pmset -g batt` in a terminal.

**M.7 ☐ Media controls**
- Do: play a song in Spotify or Music. The first time, macOS asks whether Statspad may control it: *OK*.
- Expect: the tile shows title, artist and position within 2 seconds. Play/pause, next, previous and seek work.
- If not: the exact text of the question macOS asked, and what didn't work.

**M.8 ☐ A closed player stays closed**
- Do: quit the player. Within a few seconds, tap play on the screen.
- Expect: the tile shows nothing playing, and the player does **not** open again.
- If not: what opened.

**M.9 ☐ Volume**
- Do: drag the volume bar, then tap mute.
- Expect: the Mac's volume and mute follow. The *Output* tile lists no outputs: macOS has no public way to switch
  them.
- If not: what happened.

**M.10 ☐ Remote is blocked without permission**
- Do: System Settings → Privacy & Security → Accessibility: make sure Statspad is **off**. Quit Statspad (its menu
  bar icon → Quit) and open it again.
- Expect: the setup page shows Remote greyed with "Needs Accessibility permission".
- If not: what it shows.

**M.11 ☐ Remote with permission**
- Do: turn Statspad **on** in that same list, quit and reopen Statspad, and turn Remote on in setup. On the
  screen's Remote page, move, tap, double tap, tap *Right click*, and scroll.
- Expect: each one reaches the Mac, and the pointer stays on the main display.
- If not: which gesture didn't work.

**M.12 ☐ Typing**
- Do: on the Remote page, type `hello`, then `abcdefghijklmnopqrs👍`.
- Expect: both arrive on the Mac exactly, with no `?` or `�`.
- If not: the text that arrived.

**M.13 ☐ Keychain**
- Do: open Keychain Access (⌘ Space, type `Keychain`). Click *login* on the left, type `Statspad` in the search box.
- Expect: at least one entry named Statspad.
- If not: what the search shows.

## Sign-in and updates

**M.14 ☐ Starts at sign-in**
- Do: sign out of the Mac and back in.
- Expect: the Statspad icon is in the menu bar at the top right, and the screen says **Connected**.
- If not: whether the icon is there, and what the screen shows.

**M.15 ☐ Start at sign-in turned off**
- Do: turn it off (Statspad's menu bar icon → untick *Start at sign-in*). Sign out and back in.
- Expect: Statspad does **not** start. Turn it back on afterwards.
- If not: what started.

**M.16 ☐ Update check**
- Do: menu bar icon → *Check for updates*.
- Expect: within a few seconds it says you have the latest version, or offers a newer one. Nothing installs until
  you choose *Update ready, restart*.
- If not: the message shown.

**M.17 ☐ Permissions after an update** (only when M.16 offered a newer version)
- Do: choose *Update ready, restart*. When Statspad is back, use the Remote trackpad and the Now Playing controls.
- Expect: both still work. If macOS asks for Accessibility or Automation again, note that, grant it, and check
  that both work afterwards.
- If not: which one stopped, and what *System Settings → Privacy & Security → Accessibility* shows for Statspad.

## Clean up

- ☐ Menu bar icon → *Quit Statspad*, drag Statspad from Applications to the Bin, then delete
  `~/Library/Application Support/Statspad` if you don't keep it.
- ☐ Remove Statspad from Accessibility and Automation in System Settings → Privacy & Security if you don't use
  Remote or Media.
- ☐ In Keychain Access, delete the entries named Statspad.
