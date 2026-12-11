# Security policy

## Reporting a vulnerability

Please report security problems privately, not in a public issue or pull request:

- [GitHub private vulnerability reporting](https://github.com/Bkapk/statspad/security/advisories/new) on this
  repository.

Include what you found, the steps to reproduce it, the Statspad version (`statspad version`) and your OS. We aim to
answer within 7 days. Please give us a reasonable time to fix the issue before you
publish details; we'll credit you in the release notes unless you'd rather not be named.

## Supported versions

Statspad is pre-release. Security fixes go into the latest release only.

| Version | Supported |
|---|---|
| 0.9.x | ✓ |

## What's in scope

Statspad runs a small server on your PC for screens on your own home network. Things we especially want to hear
about:

- A way to sign in, pair, or act as a screen without the PC's approval, or to use a revoked screen's key.
- A screen doing more than its permissions allow (for example pressing macros without `macros`).
- Anything a screen, a web page or an AI client can make the PC run beyond its own allowlist.
- Requests from outside the local network being accepted (with `allow_public` off).
- A secret (screen key, API key, calendar link) ending up in a file, log, response or screen it shouldn't.
- `statspad mcp` reaching more than its paired permissions and the modules that are on.

How it is designed to work is described in [docs/security.md](docs/security.md).

## Known limits (by design)

- Traffic on the LAN is plain HTTP, because the old Safari on early iPads can't use the alternatives. Use Statspad
  only on a network you trust (your home Wi-Fi with WPA2 or better) and never forward its port on your router.
- Anyone who can run programs as your user on the PC can read Statspad's data folder and talk to its loopback admin
  API. Statspad doesn't try to protect against your own user account.
