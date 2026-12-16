# Pairing, screens and troubleshooting

Every screen (tablet, phone, another browser) is paired once with the PC. It gets its own key and its own
permissions, and you can take them away at any time.

## Pair a screen

The PC shows a QR code, an address and a 6-digit code in three places: the *Pair* step of setup, **Pair a new
device** in the Statspad app, and `uv run statspad pair` in a terminal (on the pip path:
`.venv\Scripts\statspad pair`).

- **Scan the QR code** with the tablet's camera. It opens a one-time pairing link (`http://<pc>:<port>/p#t=…`) and
  the screen pairs by itself, with no typing. The link works once, for 10 minutes, and only while a pairing view on
  the PC is open. Setup, the app and the terminal all show the same link and code, so opening one doesn't break the
  QR another shows. Closing the last view ends the link and the code at once; if a view is killed instead of closed
  (the app crashed, the PC went to sleep), the link and the code keep working for up to 300 seconds. *New link* makes a fresh
  one in every view and kills the old one.
- **No camera?** On the screen, open the short address shown under the QR code (for example
  `192.168.1.20:8790/p`), type the 6-digit code and a name, and tap **Pair**. The code works once, for 10 minutes.
- **During setup, on the tablet.** Open the address the PC printed and type the setup code. That tablet becomes the
  owner's screen with every permission. The setup code is itself the approval: only someone who can see the PC's
  setup page or terminal has it.

**When the PC asks first.** A screen that pairs by link joins at once, with `view` and `media` only, and the PC shows
a notice ("Kitchen iPad paired", its IP address and the time) with **Undo** and **OK**. Undo removes it and
disconnects it at once. The PC asks before the screen joins when:

- *Ask me before a new device joins* is on (a switch next to the QR code, off by default),
- it's the very first screen (the owner's), or
- the link was made from a screen rather than from the PC.

It also always asks for a typed code. Then the screen and the PC both show a 4-digit **check number**. Approve only
if the screen in your hand shows the same number. In the terminal the question looks like
`"Kitchen iPad" (192.168.1.40) wants to pair. Allow it (view, media)? [y/N]`.

Wrong codes and wrong links are rate limited, and after 10 wrong guesses the code is thrown away. A wrong link does
not use up the real one. If a screen says the link *was already used* and you didn't use it, check the screens on
the PC for a device you don't know.

**Tip:** on a tablet, add Statspad to the Home Screen first (Safari: Share → Add to Home Screen) and pair from
there. A Home Screen app can keep its own storage, separate from the browser's.

**On Android** (Chrome 158 or newer) the QR code opens the Statspad app page (go.statspad.app) straight away, and the one-time
link goes along with it. The browser tab never uses the link up: tap *Install*, open the app from its icon and tap
*Allow*, and it pairs by itself, also when it was already running in the background. If the app already belongs to that
PC, a new scan just reconnects it. *Use this browser instead*, on the install page, goes back to the PC's page and pairs
the tab. If the
app says Chrome blocks it from your home network, open Chrome's *Settings › Site settings › All sites ›
go.statspad.app* and allow local network access.

## Permissions

Each screen has its own permissions, checked on the PC for every message and request:

| Permission | Allows |
|---|---|
| `view` | Everything you can see, plus ticking and adding to-dos (always on) |
| `media` | Play, pause and skip, volume, mute, sound output |
| `remote` | The Remote trackpad, bringing a window to the front, the clipboard |
| `macros` | Your buttons (hotkeys, apps, Lock PC), also when Statsy asks for one |
| `assistant` | Asking Statsy and seeing its chat, the PC's microphone, spoken replies, refreshing usage limits |
| `admin` | Changing Settings and the Home layout from that screen |

A screen paired with `statspad pair` gets `view` and `media`. `statspad pair view media assistant` pairs with more:
with permissions given, a screen that scans the QR code also waits for your *y*, so they can be granted. If you
approve it in setup or the app instead (while the terminal still waits), the request shows the permissions the terminal asked for, Approve grants
them, and the terminal reports the decision. A second `statspad pair` that asks for other permissions while the
first one waits is refused; the terminal always grants exactly the list its question shows.

## Manage screens

| Command | Does |
|---|---|
| `uv run statspad screens` | The paired screens: id, name, permissions, online or last seen, and from where |
| `uv run statspad allow ID PERMS` | Set a screen's permissions. This replaces the whole list, so name every permission it should keep, for example `allow ID view media macros` |
| `uv run statspad rename ID NAME` | Rename a screen |
| `uv run statspad revoke ID` | Remove a screen. If it's connected it is dropped at once and shows *This screen was removed on the PC* |

## Finding the PC again

Statspad announces the PC on your network as `statspad-<pcname>.local`, so that address keeps working when the PC's
IP changes. When a screen loses the PC it retries the last address, then works down a list: the `.local` name, the
PC's other known addresses, then the nearby addresses on the same network. It moves only to an address that proves
it's your PC (a signature made with a key only this PC and this screen know), so no other device can pull the screen
over.

### The connection doctor

About 12 seconds after a screen loses the PC, while the search above still runs, it shows the **connection
doctor**: a box to type the PC's address (checked the same way), what it has tried so far and what failed, and
*Search again*. You don't have to wait for the whole search, which can take minutes. The search goes on behind it
and moves the screen as soon as it finds the PC; when it has tried everything the doctor says *PC not found*.

Type the address with its port when Statspad runs outside 8790-8799 (every one of those ports was taken on the PC):
screens search only those ports and the last one they knew, so they can't find a port outside them by themselves.
The PC shows the address to type in the tray icon's tooltip ("Statspad is running at 192.168.1.20:51234"), in
`statspad status`, and in a note on the first setup step. Type `192.168.1.20:51234` and tap *Connect to this address*. To bring the PC
back into 8790-8799, free one of those ports, run `statspad port reset` and restart Statspad
([install.md, Port](install.md#port)).

## Troubleshooting

| You see | Try |
|---|---|
| The page doesn't load on the tablet | Check that the tablet and the PC are on the same Wi-Fi, that the firewall allows the port for **Private networks**, and that your Wi-Fi is set to **Private** in Windows ([install.md](install.md#firewall-one-time)). Then try the IP address instead of the `.local` name |
| The `.local` name doesn't work, the IP does | Some routers and older devices don't resolve `.local` names. Use the IP address; a fixed IP for the PC (a DHCP reservation in your router) makes reconnecting fastest |
| *Offline · retrying* | The PC is asleep, off, or Statspad isn't running. `uv run statspad status` on the PC tells you which. The page reconnects by itself |
| The pairing sheet shows again | The screen was removed on the PC, or its saved key was cleared (private browsing, clearing site data). Pair it again |
| *This screen isn't allowed to do that* | Give it the permission with `statspad allow` |
| The setup code doesn't work | It works once and for 10 minutes. Open the PC's setup page and tap *New code*, or run `uv run statspad setup` |
| Pairing says the code is wrong or locked | Codes last 10 minutes and wrong guesses are rate limited. Wait a minute, then show a new code on the PC (*New link*, or `uv run statspad pair` again) |
| *This pairing link was already used or has expired* | Show a new code on the PC and scan it again. If you didn't use the link, check the screens on the PC for one you don't know |
| Something else | `uv run statspad status` shows the log file; the end of it usually says what went wrong |
