# FAQ

**Is it a second monitor?**
No. Windows doesn't extend onto the tablet. Statspad is its own set of pages: stats, media, buttons, weather,
to-dos and more, made for a tablet next to the PC.

**How is it different from a Stream Deck?**
Elgato's Stream Deck is a button panel, and Stream Deck Mobile puts those buttons on a phone or tablet through an
app. Statspad opens in the tablet's browser and puts live PC stats, now playing and a trackpad remote on the same
screen as the macro buttons. It isn't made by or connected to Elgato.

**Can the tablet run anything on my PC?**
Only the actions you set up, and only from a screen you've allowed to. A macro button sends an ID, and the PC runs
the matching action from your config and refuses anything that isn't in it. Each screen also needs the `macros`
permission before its buttons work. More in [security.md](security.md).

**Which PCs does it run on?**
Windows 10 or 11 and macOS. Linux runs the server without the OS controls. See [platforms.md](platforms.md).

**Will my old tablet work?**
If its browser can open the dashboard on your Wi-Fi, try it. The page is plain ES5 JavaScript with no frameworks,
written with older Safari in mind. Tell us how it went with the device report template.

**Does it work on a phone?**
Yes, in any browser on the same network. The pages are laid out for a tablet, and they stack and scroll in portrait.

**Do I need an account?**
Not for the dashboard. Statsy, the assistant, is optional and uses the AI you pick: a local model with Ollama (no
account, replies are generated on the PC), your own OpenAI or Anthropic key, or Claude Code or the Codex CLI already
signed in on the PC. The provider may charge you for what Statsy asks. Statspad runs no paid AI service of its own.

**Does it need the internet?**
The dashboard doesn't: it loads from your PC over your home network. Some optional features make requests from the
PC: the weather forecast, your calendar link, markets, AI usage limits, and Statsy unless you use a local model. The
README lists [what goes where](../README.md#privacy). The Android app loads its page from go.statspad.app, keeps a copy
on the device and opens from that when the internet is down.

**Can I use it away from home?**
It answers only addresses on your own network, plus Tailscale's range, so a tablet on your tailnet can connect.
Never forward Statspad's port on your router.

**Does it collect anything about me?**
No. Statspad has no telemetry or analytics. The installed app checks for a new version at start and every 6 hours,
and when you ask (tray icon → *Check for updates*); turn the automatic check off with *Check for updates automatically* in the tray
menu, Settings or setup. A check reads latest.json from the GitHub release and sends nothing about you or the PC.

**Where is my data?**
In `%APPDATA%\Statspad` on the PC: settings, to-dos, buttons, the list of paired screens and the log. The calendar
link and API keys are in the Windows Credential Manager.

**Does it cost anything?**
No. Everything in Statspad today is free. Your AI provider may charge for Statsy's questions. A paid **Statspad
Pro** may come later, with extra features added on top.

**How do I keep the tablet on?**
Add Statspad to the Home Screen so it opens full screen, set Auto-Lock to Never while it's on your desk, and keep it
charging. The clock page dims after sunset and shifts a few pixels every minute against burn-in.

**Something doesn't work.**
See [troubleshooting](pairing.md#troubleshooting), then open an issue with the bug report template.
