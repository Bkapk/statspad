# Contributing to Statspad

Thanks for helping. Bug reports, device reports (which PC, which tablet, what worked) and pull requests are all
welcome.

## Before you start

- Read [AGENTS.md](AGENTS.md): the hard rules (no telemetry, LAN only, secrets in the keychain, ES5 pages for old
  Safari, nothing a screen sends runs as a command), the repo layout and how the tests are run. It applies to people
  and coding agents alike.
- For anything bigger than a small fix, open an issue first so we can agree on the approach.
- A new dashboard feature is a module: see [docs/modules.md](docs/modules.md).

## Contributor License Agreement

Statspad is licensed under the [GNU AGPL v3.0 or later](LICENSE). Before your first pull request is merged, you
need to accept the [Contributor License Agreement](CLA.md). It lets the maintainer also offer Statspad under other
terms (a later paid "Pro" edition) while the core stays free and open. You keep the copyright of your work.

## Making a change

1. Fork, then create a branch from `main`.
2. Set up: `uv sync` (Python 3.11+).
3. Make the change. Keep it focused: one fix or feature per pull request, no unrelated clean-ups.
4. Add or update tests, including the failure path.
5. Run the checks (Windows shown; on macOS use `.venv/bin/python`):

       .venv\Scripts\python -m unittest discover -s tests -t .
       node tools/check_es5.js
       node tools/test_connect.js
       uvx pyflakes statspad tools tests

6. Open a pull request and fill in the template. CI runs the same checks on Windows and macOS.

## Style

- Match the file you're editing. Python: standard library first, small functions, docstrings that say why.
- The pages (`web/*.html`) are single files in strict ES5 with no build step.
- User-facing text is short, plain English, and says what to do next.
- Commit messages: a short summary line, then what changed and why.

## Reporting a security problem

Please don't open a public issue. See [SECURITY.md](SECURITY.md).

## Conduct

Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).
