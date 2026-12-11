# Device test

A hand test on real hardware, for what the automatic tests can't reach: a real Wi-Fi, an old iPad, an address
change, a restart. It comes in stages, and you can do each one alone.

| Stage | You need | What it proves | Time |
|---|---|---|---|
| **1A** Install and modules | one PC, one screen (a tablet or a phone) | install, setup, every default module | about 15 min |
| **1B** Reconnect and revoke | the same | the screen finds the PC again after an address change, a restart and a port move; removing a screen works | about 10 min |
| **M** A Mac as the PC | a Mac, one screen | the macOS parts: [device-test-macos.md](device-test-macos.md) | about 30 min |
| **2** Two screens | one PC, two screens (a second PC is optional) | each screen has its own permissions; both work at once | about 20 min |

Do 1A, then 1B. Stage 2 starts where 1B ends.

## How to read a step

Each step is one check with one box:

**1.4 ☐ Wrong code**
- Do: what you do.
- Expect: what you should see. Mark the box ✓ when you see it.
- If not: mark the box ✗ and write down what this line asks for. Then go on to the next step.

When you report, use the step number, like 1.14. A photo of the screen is always welcome.

## What to send at the end

Send your results as a **Device report** issue: the ✓/✗ list, your notes, and this block filled in:

    PC: Windows / macOS version ___   Mac chip (Apple or Intel) ___
    Screen: model ___   iOS / Android version ___
    Statspad version (in the installer's file name) ___

## Before you start (2 minutes)

- The PC and the screen are on the **same home Wi-Fi**.
- On Windows, that Wi-Fi is set to **Private**: Settings → Network & internet → Wi-Fi → your network → Network
  profile type → Private network.
- Statspad is **not** installed yet. If it is, uninstall it first and tick *Delete the application data*, so you
  start clean.
- If another app already uses port 8765, leave it running. Statspad never touches that port.
- Testing on a Mac? Use [device-test-macos.md](device-test-macos.md) instead.

**Opening a terminal** (some steps need one): on Windows press Start, type `Terminal`, press Enter. On a Mac press
⌘ Space, type `Terminal`, press Enter. Type the command shown and press Enter. Open the terminal **after** installing
Statspad: one that was already open doesn't know the `statspad` command yet.

---

## Stage 1A · Install and modules (about 15 minutes)

### Install on the PC

**1.0 ☐ Take port 8790 first (Windows)**
- Do: this checks that Statspad still starts when another program already uses its port. Before installing, open a
  terminal (it doesn't need Statspad) and paste this line, then press Enter:

      $l = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 8790); $l.Start(); "8790 is taken"

  Leave that window open until step 1.4. (On a Mac, skip this step.)
- Expect: it prints `8790 is taken`. If it prints an error instead, something already uses 8790: that's fine too,
  go on.
- If not: the error text.

**1.1 ☐ Run the installer**
- Do: run `Statspad-Setup-<version>.exe` (on a Mac: use
  [device-test-macos.md](device-test-macos.md) instead). Accept the defaults. When it asks **Start Statspad when you sign in?**, click *Yes*.
  On the last page, leave **Run Statspad** ticked and click *Finish*.
- Expect: it finishes in under a minute, without asking for an administrator password. Nothing else gets installed
  (no Python).
- If not: the exact error text, and where in the installer it stopped.

> **Windows protected your PC?** The installer isn't signed yet. Click *More info*, then *Run anyway*.

**1.2 ☐ The setup page opens**
- Do: wait for the installer to finish. If Windows asks about the firewall, tick **Private networks** only and click
  *Allow*.
- Expect: the **Statspad window** opens on the setup page by itself (not a browser tab), and the Statspad icon appears in the notification
  area by the clock (it may be under the ^ arrow). The page shows a 6-digit **setup code** and the address for your
  screen, like `http://192.168.1.23:8791/`: with 1.0 done, the port at the end is **8791**, not 8790 (on a Mac,
  8790). Write both down. Don't set it up on the PC: the screen does that next.
- If not: whether a window or a browser opened at all, whether the icon is there, the port in the address, and what
  the page shows.

**1.3 ☐ Statspad is in the Start menu, and its menu works**
- Do: press Start and type `Statspad`. Then **right-click** the Statspad icon by the clock.
- Expect: Statspad is listed. The icon's menu shows *Open Statspad*, *Open setup*, *Show pairing
  QR*, *Stop server*, *Start at sign-in* (ticked), *Check for updates* and *Quit Statspad*. (On a Mac: it is in Applications, and the menu is the
  Statspad icon in the menu bar at the top right.) Rest the pointer on the icon: it says *Statspad is running at
  192.168.1.23:8791* (your PC's address from 1.2). In a **new** terminal, `statspad status` shows the same port.
- If not: what the search, the menu, the icon's text or `statspad status` shows.

### Set it up from the screen

**1.4 ☐ Wrong code**
- Do: close the terminal window from 1.0 (Statspad keeps port 8791 from now on). On the screen, open Safari or
  Chrome and type the address with numbers, including its port (like `192.168.1.23:8791`). The page asks for the
  setup code. Type a **wrong** code.
- Expect: a clear "wrong code" message, and you can try again.
- If not: what happened instead. If the page didn't open at all, write down the address you typed and stop here.

**1.5 ☐ Right code**
- Do: type the right code and a name for the screen ("iPad").
- Expect: the first setup step opens: *Let's set up this PC*.
- If not: the message on the screen.

**1.6 ☐ The setup steps fit the screen**
- Do: go through every step and keep the default answers, except:
  - Weather: search for your city.
  - Calendar: paste your calendar's private link (Google Calendar → Settings → your calendar → *Secret address in
    iCal format*), or skip it.
  - Statsy (the built-in assistant): pick what you have, or none.
  - Buttons: pick *Lock PC* and *Notepad*.
- Expect: on every step, no text is cut off, nothing scrolls sideways, and buttons are big enough to tap.
- If not: the step's title and a photo.

**1.7 ☐ Finish opens the dashboard**
- Do: tap *Finish*.
- Expect: the dashboard opens and says **Connected** at the top, without asking for a code again.
- If not: what the screen shows.

**1.8 ☐ Home Screen icon**
- Do: add the page to the Home Screen (iPad/iPhone Safari: Share → *Add to Home Screen*; Android Chrome: ⋮ → *Add to
  Home screen*), then open it from the new icon.
- Expect: it opens full screen with the Statspad icon (not a screenshot of the page) and says **Connected**.
- If not: what you see instead.

**1.8a ☐ The Statspad window on the PC**
- Do: on the PC, close the Statspad window (the ✕), then left-click the Statspad icon by the clock. Close it again
  and open Statspad from the Start menu. Then click each item on its left: *Overview*, *Devices*, *Pair*, *Health*,
  *Settings*, *About*.
- Expect: closing only hides the window (the icon stays, the screen stays **Connected**); a click or the Start
  menu brings it back on **Overview**, and **nothing asks for a pairing code**. *Devices* lists the screen from 1.5,
  marked as the owner and online. *Pair* shows a QR code, the address and a code for a new screen. *Health* shows a
  row for Server, Discovery and Firewall rule, then one row for every module (System, Media, Volume … Updates);
  a module that is off says Off, and a failing one says what to do. In a **new** terminal, `statspad status` shows the
  same Health rows. On *About*, *Source code* opens in your usual browser, not in a small Statspad window.
- If not: which click did what, and a photo of the window.

### Use every default module

Each module has a tile on Home or a page in the page list. One box per module.

**1.9 ☐ System**
- Do: look at the System tile, then tap it.
- Expect: CPU, memory and network change every second. The full page also shows GPU and disks.
- If not: which numbers stay still.

**1.10 ☐ Media**
- Do: play something on the PC (Spotify, or a video in a browser tab). On the screen, tap pause, then next.
- Expect: the tile shows the title within 2 seconds; pause and next work.
- If not: which player you used and what the tile shows.

**1.11 ☐ Volume and mute**
- Do: drag the volume bar, then tap mute.
- Expect: the PC's volume follows the bar; mute mutes the PC.
- If not: which part didn't follow.

**1.12 ☐ Sound output** (skip if the PC has only one output)
- Do: tap the *Output* tile and pick another output, like headphones.
- Expect: the PC's sound moves there.
- If not: what the list showed.

**1.13 ☐ Buttons (Macros)** (Windows only)
- Do: tap *Notepad*, then *Lock PC*. Sign back in.
- Expect: Notepad opens on the PC, then the PC locks.
- If not: what the button said.

**1.14 ☐ Weather**
- Do: open the Weather page.
- Expect: your city, the weather now, the next hours and 7 days.
- If not: what it shows.

**1.15 ☐ Calendar and To-dos** (the *Today* page)
- Do: open Today. Add a to-do, then tick it off.
- Expect: your next event shows (if you added a calendar); the to-do appears and ticks off.
- If not: which part, and what it shows.

**1.16 ☐ Clock**
- Do: open the Clock page.
- Expect: the right time, filling the screen.
- If not: what it shows.

**1.17 ☐ Statsy** (skip if you picked none in 1.6)
- Do: open the Statsy page and type "what's my CPU at?".
- Expect: an answer within about 10 seconds.
- If not: the message it gave.

**1.18 ☐ Remote**
- Do: open the Remote page. Move a finger on it, then tap.
- Expect: the PC's mouse pointer moves, and the tap clicks.
- If not: what happened on the PC.

**1.19 ☐ Windows** (Windows only)
- Do: look at the Windows tile, then tap one window in it.
- Expect: it lists the PC's open windows; the one you tapped comes to the front on the PC.
- If not: what the tile shows.

**1.20 ☐ Battery** (Windows only)
- Do: look at the Battery tile.
- Expect: your wireless mouse, keyboard or controller with its charge, or an empty tile if you have none.
- If not: the device name and what it shows.

**1.21 ☐ Clipboard** (Windows only)
- Do: on the screen, Settings → *Clipboard sync* → on. On the PC, copy some text.
- Expect: the copied text shows on the Clipboard tile.
- If not: what the tile shows.

Stage 1A is done. Take a break if you like: 1B continues from here.

---

## Stage 1B · Reconnect and revoke (about 10 minutes)

**1.22 ☐ The PC's address changes** (Windows; on a Mac, skip to 1.24)
- Do:
  1. On the PC: Settings → Network & internet → Wi-Fi → your network → *IP assignment* → *Edit*.
  2. Write down the address shown there (like `192.168.1.23`) before you change anything.
  3. Choose *Manual*, turn IPv4 on, and type the same address with only the last number changed (for example
     23 → 223). Fill the other boxes with what was shown before. Save.
  4. Don't touch the screen. After about 12 seconds a box to type the address (the *connection doctor*, headed
     *Looking for your PC…*) may open while the screen keeps searching: leave it alone.
- Expect: within about a minute the screen says **Connected** again by itself.
- If not: how long you waited, and what the status at the top of the screen says (tap it for details). If the
  connection doctor says *PC not found*, write down its list of checks, then tap *Search again*.

**1.23 ☐ Back to automatic**
- Do: set *IP assignment* back to **Automatic** (DHCP).
- Expect: the screen says **Connected** again within about a minute.
- If not: what the screen shows.

**1.24 ☐ PC restart**
- Do: restart the PC and sign in. Don't touch the screen.
- Expect: Statspad starts by itself (nothing to click, no browser opens), its icon is by the clock, and the screen
  says **Connected** within about a minute after you sign in. Then open Statspad from the Start menu: the setup page
  opens and says Statspad was already running, and there is still only one Statspad icon.
- If not: whether the icon is there, what the Start menu shortcut did, and what the screen shows.

**1.24a ☐ The port moves** (Windows)
- Do:
  1. Click the Statspad icon by the clock → *Stop server*.
  2. Open a terminal and paste this line (it takes 8790 and the port Statspad was using, 8791; Statspad looks for
     a free port from 8790 up, so both must be taken), then press Enter:

         $a = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 8790); $a.Start(); $b = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 8791); $b.Start(); "8790 and 8791 are taken"

     If 1.3 showed another port than 8791, it's the same test: every port from 8790 up to that one must be taken,
     and Statspad then moves to the first free one after it.
  3. Click the Statspad icon → *Start server*. Don't touch the screen.
- Expect: the icon's text says *Statspad is running at 192.168.1.23:8792* (your PC's address) after a few seconds,
  and in a new terminal `statspad status` shows `Running: yes, on port 8792` (Statspad saved the new port). The
  screen says **Connected** again within about a minute **without asking for a
  code**, and its address now ends in `:8792`. Then close the terminal from step 2: Statspad stays on 8792.
- If not: the port the icon and `statspad status` show, how long you waited, and what the screen shows (tap the
  status at the top for details).

**1.25 ☐ Remove the screen**
- Do: open a new terminal on the PC and type `statspad screens`. Find the line with your screen's name ("iPad"); the code at
  the start of that line is its ID. Type `statspad revoke ` and that ID, then press Enter.
- Expect: the screen drops at once, shows *This screen was removed on the PC*, then asks for a code again.
  Reloading the page doesn't get it back in.
- If not: what the screen shows.

**1.26 ☐ Pair the screen again** (this sets up Stage 2)
- Do: in the terminal, type `statspad pair`. It shows a 6-digit code. On the screen, type that code.
- Expect: the screen says **Connected** again.
- If not: the message on the screen or in the terminal. If the terminal says `statspad` isn't recognized, close it,
  open a new one and try again; if it still isn't, write that down.

---

## Stage M · A Mac as the PC

The Mac checklist has its own page: [device-test-macos.md](device-test-macos.md).

---

## Stage 2 · Two screens (about 20 minutes)

You need the PC from Stage 1B with screen 1 paired. Screen 1 is the **owner**: it may change everything. New
screens only get the permissions you give them. Screen 2 is any other tablet, phone or laptop browser.

**2.1 ☐ Start pairing**
- Do: on screen 1, Settings → Setup → *Open setup* → *Pair a screen*.
- Expect: a 6-digit code and a QR code.
- If not: what screen 1 shows.

**2.2 ☐ Same check number**
- Do: on screen 2, open the PC's address, type the code and the name "Screen 2".
- Expect: screen 1 and screen 2 show the **same 4-digit check number**.
- If not: both numbers.

**2.3 ☐ Approve**
- Do: on screen 1, tap *Approve*.
- Expect: screen 2 says **Connected**. Screen 1 lists Screen 2 with *View* and *Media* on.
- If not: what each screen shows.

**2.4 ☐ Both show the same song**
- Do: play music on the PC.
- Expect: both screens show the same song.
- If not: which screen is wrong.

**2.5 ☐ Both follow a pause**
- Do: tap pause on screen 2.
- Expect: the music pauses, and both screens show it paused within 2 seconds.
- If not: which screen lagged, and by how long.

**2.6 ☐ Screen 2 can't do what it wasn't given**
- Do: on screen 2, tap *Lock PC*, then try the Remote page.
- Expect: both are refused with *This screen isn't allowed to do that (change it on the PC)*. Nothing happens on the
  PC. The same buttons still work on screen 1.
- If not: what happened on the PC.

**2.7 ☐ Give one permission**
- Do: on screen 1, Settings → Setup → *Open setup* → *Pair a screen*. Under Screen 2, tap **Remote** so it's on.
- Expect: the Remote page now works on screen 2 (reloading the page is fine). *Lock PC* is still refused.
- If not: what screen 2 shows.

**2.8 ☐ Take it away again**
- Do: tap **Remote** under Screen 2 again so it's off.
- Expect: the Remote page on screen 2 is refused again.
- If not: what still works.

**2.9 ☐ Screen 2 can't open setup**
- Do: on screen 2, add `/setup` to the end of the address and open it (like `192.168.1.23:8792/setup`, with the port `statspad status` shows).
- Expect: *This screen isn't allowed to change settings (it needs admin).* Nothing can be changed.
- If not: what screen 2 could change.

**2.10 ☐ Remove one, keep the other**
- Do: in a terminal on the PC, type `statspad screens`, find Screen 2's ID (the code at the start of its line), and
  type `statspad revoke ` and that ID.
- Expect: screen 2 shows *This screen was removed on the PC*. Screen 1 stays **Connected**, and pause/play still
  works there.
- If not: what screen 1 shows.

**2.11 ☐ Pair screen 2 again**
- Do: repeat 2.1 to 2.3.
- Expect: screen 2 says **Connected**.
- If not: the step where it failed.

**2.12 ☐ Both come back after a restart**
- Do: restart the PC and sign in. Don't touch either screen.
- Expect: both screens say **Connected** by themselves within about a minute.
- If not: which one didn't, and what it shows.

### Optional: a second PC (5 minutes)

Only if a second PC with Statspad set up is on the same Wi-Fi (PC 2).

**2.13 ☐ A screen stays with its own PC**
- Do: in a terminal on PC 1, type `statspad stop` (or the Statspad icon → *Stop server*). Wait until screen 1 shows the connection doctor (about 12
  seconds). Type PC 2's address there and tap *Connect to this address*.
- Expect: *That is a different PC. Open its address to pair with it.* Screen 1 does **not** connect to PC 2.
- If not: what screen 1 shows.

**2.14 ☐ Back to PC 1**
- Do: in the terminal on PC 1, type `statspad start` (or the Statspad icon → *Start server*).
- Expect: screen 1 says **Connected** again, without a new code.
- If not: what it shows.

---

## Clean up

- ☐ If you changed the PC's address in 1.22: *IP assignment* is back on **Automatic**.
- ☐ The terminals from 1.0 and 1.24a are closed (that frees ports 8790 and 8791).
- ☐ Keep Statspad if you use it. Otherwise uninstall it. Windows: Settings → Apps → Installed apps → Statspad →
  Uninstall, and tick *Delete the application data*; afterwards `%APPDATA%\Statspad` is gone and Credential Manager
  has no "Statspad" entries. Mac: its menu bar icon → *Quit*, drag it from Applications to the Bin, then delete
  `~/Library/Application Support/Statspad` and the "Statspad" entries in Keychain Access.
- ☐ On a Mac: remove Statspad from Accessibility and Automation if you don't use Remote or Media.
- ☐ Remove the Home Screen icons if you like.
